"""Part of the core/google_services.py split (B25): google_services_gmail. Move only — see core/google_services.py for the facade."""

import datetime
import html
import json
import os
import threading
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime, parseaddr
from pathlib import Path
from .google_services_helpers import GMAIL_COMPOSE_SCOPE, GMAIL_READONLY_SCOPE, GMAIL_SEND_SCOPE, _MONTHS, _google_api_failure, _short  # INTENTIONAL (B25): shared names
from .google_services_services import _granted_scopes, _is_scope_error, _load_credentials, _mail_read_service_or_failure, _read_scope_missing_message, _scope_missing_message, _service_or_failure, _write_service_or_failure  # INTENTIONAL (B25): service family
from .google_services_calendar import _local_tz  # INTENTIONAL (B25): _message_time converts to local time; calendar does not import gmail, so no cycle
from . import injection  # INTENTIONAL (B25): module-level injection, as in the old module
from .connector_sync import (  # GAPS-7: the shared sync engine
    DEFAULT_PAGE_SIZE, MAX_LIST_ITEMS, describe_partial, paginate)


_SEND_LOCK = threading.RLock()


def _read_scope_failure(required_scope: str, action: str):
    """Phase 14 (14a): the read-scope check, run AFTER
    _service_or_failure hands back a service — so the existing
    tests keep patching _service_or_failure and the check still
    applies in production. Returns the scope sentence when the
    stored sign-in's granted scopes provably lack the scope, else
    None. None granted scopes means \"don't guess\": the read
    proceeds and the API's own refusal is classified instead
    (the _is_scope_error backstop in each read path)."""
    try:
        creds = _load_credentials()
    except Exception:  # noqa: BLE001 — unreadable creds: don't guess
        return None
    granted = _granted_scopes(creds) if creds is not None else None
    if granted is not None and required_scope not in granted:
        return _read_scope_missing_message(action)
    return None


def _record_mail_egress(purpose: str, what: str = "mail-request",
                        dedupe_seconds: int = 0,
                        bytes_band: str = "<1KB") -> None:
    try:
        from . import record_family as _rf

        if _rf.tool_egress_covers("google-gmail", what):
            return
        _rf.record_egress_quiet(
            "google-gmail", what, purpose=purpose,
            bytes_band=bytes_band,
            dedupe_seconds=dedupe_seconds)
    except Exception:
        pass


def _header(headers: list, name: str) -> str:
    if not isinstance(headers, list):
        return ""
    for h in headers:
        if not isinstance(h, dict):
            continue
        if str(h.get("name") or "").lower() == name.lower():
            value = h.get("value")
            return value if isinstance(value, str) else ""
    return ""


def _valid_limit(value, default, cap):
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(1, min(value, cap))


def _response_field(response, name):
    if not isinstance(response, dict):
        return ""
    value = response.get(name)
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or len(value) > 200 or any(
            ch.isspace() or ord(ch) < 32 or ord(ch) == 127
            for ch in value):
        return ""
    return value


def _decode_mime(value: str) -> str:
    try:
        return str(make_header(decode_header(value)))
    except Exception:  # noqa: BLE001
        return value


def _clean_line(value, cap: int = 200) -> str:
    text = " ".join(str(value or "").split())
    text = "".join(
        ch for ch in text if ord(ch) >= 32 and ord(ch) != 127
        and ch not in "\u202a\u202b\u202c\u202d\u202e"
                      "\u2066\u2067\u2068\u2069\u200b\ufeff")
    if len(text) > cap:
        text = text[:cap - 1].rstrip() + "…"
    return text


def _sender_name(from_value: str) -> str:
    name, addr = parseaddr(from_value or "")
    name = _clean_line(_decode_mime(name))
    return name or _clean_line(addr) or "Unknown sender"


def _message_time(date_value: str, today: datetime.date) -> str:
    try:
        when = parsedate_to_datetime(date_value)
    except Exception:  # noqa: BLE001
        return ""
    if when is None:
        return ""
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    when = when.astimezone(_local_tz())
    if when.date() == today:
        return f"{when:%H:%M}"
    return f"{when.day} {_MONTHS[when.month - 1]} {when:%H:%M}"


def _render_message(svc, stub: dict, today: datetime.date,
                    stub_id: bool = False,
                    body_text=None) -> list[str]:
    try:
        msg = (
            svc.users()
            .messages()
            .get(userId="me", id=stub.get("id"), format="metadata")
            .execute()
        )
    except Exception:  # noqa: BLE001 — one bad message shouldn't sink the list
        return []
    if not isinstance(msg, dict):
        return []
    payload = msg.get("payload")
    headers = payload.get("headers") if isinstance(payload, dict) else []
    sender = _sender_name(_header(headers, "From"))
    subject = _clean_line(
        _decode_mime(_header(headers, "Subject"))) or "(no subject)"
    when = _message_time(_header(headers, "Date"), today)
    lines = [f"• {sender} — {subject}" + (f" ({when})" if when else "")]
    cc = _clean_line(_decode_mime(_header(headers, "Cc")))
    if cc:
        lines.append(f"  Cc: {cc}")
    if stub_id and stub.get("id"):
        rfc_id = _clean_line(_header(headers, "Message-ID"), cap=300)
        if rfc_id:
            lines[0] += f" [message-id: {rfc_id}]"
        thread_id = _clean_line(
            stub.get("threadId") or msg.get("threadId"), cap=300)
        if thread_id:
            lines[0] += f" [thread-id: {thread_id}]"
        # The id is how the brain names THIS message later
        # (e.g. download_email_attachment) — #25.
        lines[0] += f" [id: {_clean_line(stub['id'], cap=300)}]"
    raw_snippet = msg.get("snippet")
    snippet = _clean_line(
        html.unescape(raw_snippet) if isinstance(raw_snippet, str)
        else "", cap=140)
    if snippet:
        lines.append(f"  {snippet}")
    if body_text:
        lines.append(f"  {_clean_line(body_text, cap=700)}")
    return lines


def _list_messages(svc, query: str, limit: int):
    """Lists messages through the shared sync engine (GAPS-7): pages
    of at most 100 until ``limit`` items or exhaustion, each page
    retried on transient failures. Returns the old listing shape
    ({"messages": [...], "resultSizeEstimate": ... — the estimate
    rides on the first page only) plus the engine's completeness
    report ("complete", "pages", "retries", "stopped", "error") —
    callers disclose a partial set with the reason instead of
    presenting it as the whole inbox. Before GAPS-7 this was one
    list call capped at 25, the nextPageToken never followed."""
    # ``limit`` None means exhaust every page (the sync's full
    # incremental fetch); an int caps the walk at that many items.
    if limit is None:
        page_size = DEFAULT_PAGE_SIZE
    else:
        page_size = max(1, min(int(limit), DEFAULT_PAGE_SIZE))
    estimate = {"value": 0}

    def fetch_page(token):
        kwargs = dict(userId="me", q=query, labelIds=["INBOX"],
                      maxResults=page_size)
        if token:
            kwargs["pageToken"] = token
        result = svc.users().messages().list(**kwargs).execute()
        if not isinstance(result, dict):
            result = {}
        if token is None:
            raw_estimate = result.get("resultSizeEstimate")
            estimate["value"] = (
                raw_estimate if isinstance(raw_estimate, int)
                and not isinstance(raw_estimate, bool)
                and raw_estimate >= 0 else 0)
        messages = result.get("messages")
        return (messages if isinstance(messages, list) else [],
                result.get("nextPageToken"))

    walked = paginate(fetch_page, page_size=page_size, limit=limit)
    seen_ids = set()
    unique = []
    for stub in walked["items"]:
        if not isinstance(stub, dict):
            continue
        sid = str(stub.get("id") or "")
        if sid and sid in seen_ids:
            continue
        if sid:
            seen_ids.add(sid)
        unique.append(stub)
    walked = dict(walked, items=unique)
    purpose = "to read your mail"
    if not walked["complete"]:
        purpose += ("; only part of it loaded"
                    if walked["items"]
                    else "; the attempt did not succeed")
    _record_mail_egress(purpose, dedupe_seconds=3600)
    return {
        "messages": walked["items"],
        "resultSizeEstimate": estimate["value"],
        "complete": walked["complete"],
        "pages": walked["pages"],
        "retries": walked["retries"],
        "stopped": walked["stopped"],
        "error": walked["error"],
    }


def unread_email(limit: int = 8) -> str:
    """The unread mail waiting in the inbox, newest-listed first."""
    svc, failure = _mail_read_service_or_failure("your mail")
    if svc is None:
        return failure
    scope_failure = _read_scope_failure(GMAIL_READONLY_SCOPE, "reading")
    if scope_failure is not None:
        return scope_failure
    limit = _valid_limit(limit, 8, MAX_LIST_ITEMS)
    try:
        listing = _list_messages(svc, "is:unread", limit)
    except Exception as e:  # noqa: BLE001
        if _is_scope_error(e):
            return _read_scope_missing_message("reading")
        return _google_api_failure(e, "your mail")
    # B2 (follow-up): a scope refusal arrives through the
    # partial-listing path, not the except path — paginate turns
    # a failed page into an incomplete listing (the error rides
    # in listing["error"]), so the except above never sees it. A
    # scope error is permanent, never a transient page failure:
    # say so up front instead of "couldn't load the rest".
    if (not listing.get("complete", True)
            and _is_scope_error(
                Exception(str(listing.get("error") or "")))):
        return _read_scope_missing_message("reading")
    stubs = listing.get("messages") or []
    if not stubs:
        # A failed first page is a read failure, never "inbox
        # zero" — the engine reports it instead of raising. A
        # scope refusal surfaces as the scope sentence, not a
        # generic fetch failure (the _is_scope_error backstop:
        # paginate swallows the page error into listing["error"]).
        if not listing.get("complete", True):
            if _is_scope_error(Exception(listing.get("error") or "")):
                return _read_scope_missing_message("reading")
            return ("Couldn't read your mail just now"
                    f"{describe_partial(listing)}.")
        return "No unread email — inbox zero."
    # Snoozed mail stays in the inbox on Google's side but is
    # hidden from VYUK's own inbox surfaces while the snooze is
    # active (Stage 0 features batch 2, item 20). The count
    # below names what was hidden, so a fully-snoozed inbox is
    # never reported as inbox zero.
    hidden = 0
    snoozed = _active_snooze_ids()
    if snoozed:
        kept = [s for s in stubs
                if str(s.get("id") or "") not in snoozed]
        hidden = len(stubs) - len(kept)
        stubs = kept
    if not stubs:
        return (f"No unread email showing — {hidden} snoozed "
                f"{'mail' if hidden == 1 else 'mails'} will be "
                "back in your inbox when the time comes.")
    today = datetime.datetime.now().astimezone().date()
    lines: list[str] = []
    total = listing.get("resultSizeEstimate")
    if isinstance(total, bool) or not isinstance(total, int) \
            or total < 0:
        total = 0
    if total and total < len(stubs) + hidden:
        total = 0
    if total:
        # resultSizeEstimate is exactly what its name says — an
        # ESTIMATE (Gmail documents it as approximate). Never present
        # it as an exact count.
        lines.append(
            f"You have about {total} unread email{'s' if total != 1 else ''}:")
    else:
        # No estimate from Gmail: the headline still leads
        # with a count (#36) — of exactly what is listed.
        lines.append(
            f"{len(stubs)} unread message"
            f"{'s' if len(stubs) != 1 else ''} "
            "(the latest ones):")
    failed = 0
    body_lines: list[str] = []
    for stub in stubs:
        rendered = _render_message(svc, stub, today)
        if rendered:
            body_lines.extend(rendered)
        else:
            failed += 1
    # Senders/subjects/snippets are untrusted content (v5.3): the
    # rendered messages go to the brain inside the envelope; VYUK's
    # own count header and load-failure trailer stay outside it.
    if body_lines:
        lines.append(injection.wrap_untrusted("email", "\n".join(body_lines)))
    if failed:
        lines.append(
            f"({failed} message{'s' if failed != 1 else ''} couldn't be loaded.)")
    if hidden:
        lines.append(
            f"({hidden} snoozed — "
            f"{'it is' if hidden == 1 else 'they are'} back in your "
            "inbox when the time comes.)")
    if not listing.get("complete", True):
        # GAPS-7: a partial set is disclosed with the reason, never
        # silently presented as the whole inbox.
        lines.append(
            f"(Couldn't load the rest of your mail — showing "
            f"{len(stubs)} of them{describe_partial(listing)}.)")
    return "\n".join(lines)


def unread_count(limit: int = 50) -> int:
    """The number of unread messages in the inbox (an exact count
    of what is listed, never the resultSizeEstimate — Gmail
    documents that as approximate). Snoozed mail is excluded,
    mirroring unread_email. Returns 0 when not connected or on
    any read failure (the caller omits the clause, never fakes
    a number). UI Phase 1 (2026-11-24): the Home greeting's
    unread clause needs a count, and unread_email returns prose.
    """
    svc, _failure = _mail_read_service_or_failure("your mail")
    if svc is None:
        return 0
    if _read_scope_failure(GMAIL_READONLY_SCOPE, "reading") is not None:
        return 0
    limit = _valid_limit(limit, 50, 500)
    try:
        listing = _list_messages(svc, "is:unread", limit)
    except Exception:  # noqa: BLE001
        return 0
    stubs = listing.get("messages") or []
    snoozed = _active_snooze_ids()
    if snoozed:
        stubs = [s for s in stubs
                 if str(s.get("id") or "") not in snoozed]
    return len(stubs)


def _decode_body_bytes(raw: bytes, part: dict) -> str:
    charset = ""
    for header in (part or {}).get("headers") or []:
        if str(header.get("name") or "").lower() == "content-type":
            for piece in str(header.get("value") or "").split(";"):
                piece = piece.strip()
                if piece.lower().startswith("charset="):
                    charset = piece.split("=", 1)[1].strip().strip('"')
    for encoding in (charset, "utf-8"):
        if not encoding:
            continue
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


def _message_body_text(svc, message_id: str) -> str:
    """A message's body as plain text (#25): the first
    text/plain part of the full payload, base64-decoded,
    whitespace-collapsed and capped at 600 characters.
    HTML-only mail falls back to its text/html part with
    the tags stripped. '' when nothing readable is there
    or the fetch fails."""
    import base64
    import re

    try:
        msg = (
            svc.users()
            .messages()
            .get(userId="me", id=message_id, format="full")
            .execute()
        )
    except Exception:  # noqa: BLE001
        return ""
    queue = [(msg or {}).get("payload") or {}]
    html_part = ""
    html_part_owner = {}
    while queue:
        part = queue.pop(0)
        if not isinstance(part, dict):
            continue
        mime = (part.get("mimeType") or "").lower()
        disposition = ""
        for header in part.get("headers") or []:
            if str(header.get("name") or "").lower() \
                    == "content-disposition":
                disposition = str(
                    header.get("value") or "").lower()
        attached = bool((part.get("filename") or "").strip()) \
            or disposition.startswith("attachment")
        data_field = ((part.get("body") or {}).get("data") or "")
        if attached:
            data_field = ""
        if data_field and mime == "text/plain":
            try:
                raw = base64.urlsafe_b64decode(
                    data_field + "=" * (-len(data_field) % 4))
                text = " ".join(_decode_body_bytes(
                    raw, part).split())
            except Exception:  # noqa: BLE001
                return ""
            return text[:600] + ("…" if len(text) > 600 else "")
        if data_field and mime == "text/html" and not html_part:
            html_part = data_field
            html_part_owner = part
        queue.extend(part.get("parts") or [])
    if html_part:
        try:
            raw = base64.urlsafe_b64decode(
                html_part + "=" * (-len(html_part) % 4))
            text = _decode_body_bytes(raw, html_part_owner)
        except Exception:  # noqa: BLE001
            return ""
        text = re.sub(
            r"(?is)<(script|style|head)\b[^>]*>.*?</\1\s*>",
            " ", text)
        text = re.sub(r"(?s)<!--.*?-->", " ", text)
        text = html.unescape(
            " ".join(re.sub(r"<[^>]+>", " ", text).split()))
        return text[:600] + ("…" if len(text) > 600 else "")
    return ""


def search_email(query: str, limit: int = 6,
                 include_body: bool = False) -> str:
    """Searches the inbox with a Gmail query (from:, subject:, words…).

    Every result carries its message id; include_body also
    reads each message's full text (#25)."""
    svc, failure = _mail_read_service_or_failure("your mail", "searching")
    if svc is None:
        return failure
    scope_failure = _read_scope_failure(GMAIL_READONLY_SCOPE, "searching")
    if scope_failure is not None:
        return scope_failure
    if not isinstance(query, str):
        return "Give me something to search for — a name, a subject, or a word."
    query = " ".join(query.split())
    if not query:
        return "Give me something to search for — a name, a subject, or a word."
    if len(query) > 500:
        return ("That search is too long — keep it under 500 "
                "characters and try again.")
    tokens = [token.strip("(){}[],;<>\"'").lower().rstrip(".")
              for token in query.split()]
    for first, second in zip(tokens, tokens[1:]):
        if first == "not" and second in (
                "in:inbox", "label:inbox", "l:inbox"):
            return (
                "I search the inbox only, so a query with "
                f"'not {second}' would not look where it says — "
                "remove that part and search the inbox, or check "
                "that folder in Gmail.")
    for operator in ("in:sent", "in:spam", "in:trash", "in:drafts",
                     "in:anywhere", "in:chats", "in:all", "-in:inbox",
                     "label:sent", "label:spam", "label:trash",
                     "label:drafts", "label:all", "-label:inbox",
                     "l:sent", "l:spam", "l:trash", "l:drafts",
                     "l:all", "-l:inbox"):
        if operator in tokens:
            return (
                "I search the inbox only, so a query with "
                f"'{operator}' would not look where it says — "
                "remove that part and search the inbox, or check "
                "that folder in Gmail.")
    limit = _valid_limit(limit, 6, MAX_LIST_ITEMS)
    try:
        listing = _list_messages(svc, query, limit)
    except Exception as e:  # noqa: BLE001
        if _is_scope_error(e):
            return _read_scope_missing_message("searching")
        return _google_api_failure(e, "your mail")
    # B2 (follow-up): same partial-listing route as unread_email
    # — a scope refusal rides in listing["error"], never the
    # except above. Permanent, not transient: say so up front.
    if (not listing.get("complete", True)
            and _is_scope_error(
                Exception(str(listing.get("error") or "")))):
        return _read_scope_missing_message("searching")
    stubs = listing.get("messages") or []
    if not stubs:
        # A failed first page is a read failure, never "no emails
        # found" — the engine reports it instead of raising. A
        # scope refusal surfaces as the scope sentence (the
        # listing["error"] backstop — see unread_email).
        if not listing.get("complete", True):
            if _is_scope_error(Exception(listing.get("error") or "")):
                return _read_scope_missing_message("searching")
            return ("Couldn't search your mail just now"
                    f"{describe_partial(listing)}.")
        return (f"No emails found in your inbox for "
                f"'{_clean_line(query)}'.")
    today = datetime.datetime.now().astimezone().date()
    lines: list[str] = []
    failed = 0
    body_lines: list[str] = []
    for stub in stubs:
        rendered = _render_message(
            svc, stub, today, stub_id=True,
            body_text=(_message_body_text(svc, stub.get("id"))
                       if include_body is True else None))
        if rendered:
            body_lines.extend(rendered)
        else:
            failed += 1
    estimate = listing.get("resultSizeEstimate")
    if isinstance(estimate, bool) or not isinstance(estimate, int) \
            or estimate < 0:
        estimate = 0
    if estimate > len(stubs):
        lines.append(
            f"Showing {len(stubs)} of about {estimate} matching "
            "emails in your inbox:")
    if body_lines:
        lines.append(injection.wrap_untrusted("email", "\n".join(body_lines)))
    if failed:
        lines.append(
            f"({failed} message{'s' if failed != 1 else ''} couldn't be loaded.)")
    if not listing.get("complete", True):
        # GAPS-7: a partial set is disclosed with the reason, never
        # silently presented as the whole result.
        lines.append(
            f"(Couldn't load the rest — showing "
            f"{len(stubs)} of them{describe_partial(listing)}.)")
    return "\n".join(lines)


def recent_messages(limit: int = 20) -> list[dict]:
    """The inbox as structured data — NOT a tool.

    Powers the Inbox view (Stage 0 features batch 1): the newest
    messages as {"id", "sender", "subject", "when", "snippet"}
    dicts, newest first. Same never-raises contract as the other
    reads: not connected, missing libraries, or any Google-side
    failure all come back as an empty list, which callers read as
    "nothing to show". A partial page walk still returns whatever
    messages did land.
    """
    svc, _failure = _mail_read_service_or_failure("your mail")
    if svc is None:
        return []
    if _read_scope_failure(GMAIL_READONLY_SCOPE, "reading") is not None:
        return []
    limit = _valid_limit(limit, 20, 50)
    try:
        listing = _list_messages(svc, "", limit)
    except Exception:  # noqa: BLE001
        return []
    stubs = listing.get("messages") or []
    today = datetime.datetime.now().astimezone().date()
    out: list[dict] = []
    # Snoozed mail is hidden from the inbox surface while the
    # snooze is active (Stage 0 features batch 2, item 20) —
    # explicit search still finds it.
    snoozed = _active_snooze_ids()
    if snoozed:
        stubs = [s for s in stubs
                 if str(s.get("id") or "") not in snoozed]
    for stub in stubs:
        try:
            msg = (
                svc.users()
                .messages()
                .get(userId="me", id=stub.get("id"), format="metadata")
                .execute()
            )
        except Exception:  # noqa: BLE001 — one bad message shouldn't sink the list
            continue
        if not isinstance(msg, dict):
            continue
        payload = msg.get("payload")
        headers = payload.get("headers") \
            if isinstance(payload, dict) else []
        raw_snippet = msg.get("snippet")
        snippet = _clean_line(
            html.unescape(raw_snippet)
            if isinstance(raw_snippet, str) else "", cap=140)
        out.append(
            {
                "id": str(stub.get("id") or ""),
                "sender": _sender_name(_header(headers, "From")),
                "subject": _clean_line(
                    _decode_mime(_header(headers, "Subject")))
                or "(no subject)",
                "when": _message_time(_header(headers, "Date"), today),
                "snippet": snippet,
            }
        )
    return out


def message_body(message_id: str) -> str:
    """One message's body as plain text — NOT a tool.

    Powers the Inbox view's reading pane (Stage 0 features batch
    1): the first text/plain part, whitespace-collapsed and capped
    at 600 characters (see ``_message_body_text``). "" when the id
    is empty, the message can't be read, or nothing readable is
    there — never raises.
    """
    message_id = str(message_id or "").strip()
    if not message_id:
        return ""
    svc, _failure = _mail_read_service_or_failure("your mail")
    if svc is None:
        return ""
    if _read_scope_failure(GMAIL_READONLY_SCOPE, "reading") is not None:
        return ""
    try:
        body = _message_body_text(svc, message_id)
    except Exception:  # noqa: BLE001
        body = ""
    _record_mail_egress(
        "to open a message in your inbox"
        + ("" if body else "; nothing readable came back"))
    return body


# ----------------------------------------------------------------------
# Email triage (Phase 14, 14a).
#
# The deterministic triage tool (C-14a-2): the same unread fetch
# as unread_email, but each message gets a deterministic class —
# needs-reply / FYI / snoozed — from rules written down below
# and pinned in tests, not from the model's mood. The LLM may
# summarise the triage output; it may not re-decide it. A
# snoozed mail is listed as "snoozed" (sender/subject only, no
# body read — it was deferred, so no fetch is spent on it),
# unlike unread_email, which hides snoozed mail: triage is the
# "what needs a reply" view, and a deferred item is an explicit
# "not now", not an absence (D-A43).
# ----------------------------------------------------------------------

_TRIAGE_REQUEST_PHRASES = (
    "could you", "can you", "would you", "will you",
    "do you", "are you", "let me know",
    "send me", "need you to", "get back to me", "follow up",
    "shall i", "should i",
)

# Single words, matched on word boundaries — a substring match
# would misread "confirmed" (an FYI: "your appointment is
# confirmed") as a request to confirm.
_TRIAGE_REQUEST_WORDS = ("please", "reply", "confirm")


_TRIAGE_NO_REPLY_PHRASES = (
    "do not reply", "don't reply", "no reply needed",
    "no need to reply", "not monitored", "unmonitored mailbox",
    "automated message", "automatically generated",
)


def _classify_triage(subject: str, text: str,
                     sender: str = "") -> str:
    """One message's triage class, from deterministic rules: it
    needs a reply when it asks a direct question (a "?") or makes
    an explicit request to the owner (a pinned phrase from
    _TRIAGE_REQUEST_PHRASES, or a pinned word from
    _TRIAGE_REQUEST_WORDS matched on word boundaries); anything
    else is FYI. Pure — no service, no model — so the rules are
    pinned in tests."""
    import re

    hay = f"{subject or ''} {text or ''}".lower()
    local = str(sender or "").split("@")[0].lower()
    local = "".join(ch for ch in local if ch.isalnum())
    if local in ("noreply", "donotreply", "noone", "mailerdaemon",
                 "postmaster", "notifications", "notification"):
        return "FYI"
    if any(phrase in hay for phrase in _TRIAGE_NO_REPLY_PHRASES):
        return "FYI"
    if "?" in hay:
        return "needs-reply"
    for phrase in _TRIAGE_REQUEST_PHRASES:
        if phrase in hay:
            return "needs-reply"
    for word in _TRIAGE_REQUEST_WORDS:
        if re.search(r"\b" + re.escape(word) + r"\b", hay):
            return "needs-reply"
    return "FYI"


def _triage_fetch(svc, stub: dict, today: datetime.date):
    """One unread message's triage fields: sender, subject, when,
    snippet, and the first 600 chars of body (for classification).
    None when the message can't be loaded — one bad message
    never sinks the triage."""
    try:
        msg = (
            svc.users()
            .messages()
            .get(userId="me", id=stub.get("id"), format="metadata")
            .execute()
        )
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(msg, dict):
        return None
    payload = msg.get("payload")
    headers = payload.get("headers") \
        if isinstance(payload, dict) else []
    raw_snippet = msg.get("snippet")
    snippet = _clean_line(
        html.unescape(raw_snippet)
        if isinstance(raw_snippet, str) else "", cap=300)
    return {
        "id": _clean_line(stub.get("id"), cap=300),
        "sender": _sender_name(_header(headers, "From")),
        "sender_addr": parseaddr(
            _header(headers, "From"))[1],
        "subject": _clean_line(
            _decode_mime(_header(headers, "Subject")))
        or "(no subject)",
        "when": _message_time(_header(headers, "Date"), today),
        "snippet": snippet,
        "body": _message_body_text(svc, stub.get("id")),
    }


def triage_inbox(limit: int = 8) -> dict:
    """The deterministic triage as structured data (Phase 14, 14d).

    The same fetch + rule classification as `get_email_triage`,
    returned as a dict so the morning briefing (and the digest)
    can consume it without re-listing the inbox or parsing a
    rendered sentence — the §9 speed rule: the triage output
    feeds the briefing, the briefing never re-fetches mail.
    Returns {"ok": True, "unread", "needs_reply", "fyi",
    "snoozed", "rows", "failed", "partial", "partial_text"} —
    each row is {"id", "sender", "subject", "when", "class"}
    (snoozed rows resolve sender/subject from the snooze store,
    as the string render does) — or {"ok": False, "error": ...}
    on a failed fetch, never an empty inbox on a failure. No
    body text is returned: the briefing names who needs a reply
    and how many, and a subject is read only when the user asks
    for the detail in a turn."""
    svc, failure = _service_or_failure("gmail", "your mail")
    if svc is None:
        return {"ok": False, "error": failure}
    scope_failure = _read_scope_failure(GMAIL_READONLY_SCOPE, "reading")
    if scope_failure is not None:
        return {"ok": False, "error": scope_failure}
    limit = _valid_limit(limit, 8, MAX_LIST_ITEMS)
    try:
        listing = _list_messages(svc, "is:unread", limit)
    except Exception as e:  # noqa: BLE001
        if _is_scope_error(e):
            return {"ok": False,
                    "error": _read_scope_missing_message("reading")}
        return {"ok": False,
                "error": _google_api_failure(e, "your mail")}
    stubs = listing.get("messages") or []
    if not stubs:
        # A failed first page is a read failure, never "inbox
        # zero" — same discipline as unread_email. A scope
        # refusal surfaces as the scope sentence (the
        # listing["error"] backstop — see unread_email).
        if not listing.get("complete", True):
            if _is_scope_error(Exception(listing.get("error") or "")):
                return {"ok": False,
                        "error": _read_scope_missing_message("reading")}
            return {"ok": False,
                    "error": ("Couldn't read your mail just now"
                              f"{describe_partial(listing)}.")}
        return {"ok": True, "unread": 0, "needs_reply": [], "fyi": [],
                "snoozed": [], "rows": [], "failed": 0,
                "partial": False, "partial_text": ""}
    snoozed = _active_snooze_ids()
    snoozed_stubs = []
    kept = []
    for stub in stubs:
        if snoozed and str(stub.get("id") or "") in snoozed:
            snoozed_stubs.append(stub)
        else:
            kept.append(stub)
    today = datetime.datetime.now().astimezone().date()
    rows = []
    failed = 0
    for stub in kept:
        fetched = _triage_fetch(svc, stub, today)
        if fetched is None:
            failed += 1
            continue
        fetched["class"] = _classify_triage(
            fetched["subject"],
            fetched["body"] or fetched["snippet"],
            fetched.get("sender_addr", ""))
        rows.append(fetched)
    stored = _load_snoozed()
    for stub in snoozed_stubs:
        row = {
            "id": str(stub.get("id") or ""),
            "sender": None, "subject": None, "when": "",
            "snippet": "", "body": "", "class": "snoozed",
            "snoozed_stub": stub,
        }
        # Sender/subject unknown without a fetch — the snooze
        # store recorded them when the mail was snoozed.
        match = next(
            (s for s in stored
             if str(s.get("message_id") or "") == row["id"]),
            None)
        row["sender"] = (_clean_line(
            match.get("sender") if match else None)
            or "Unknown sender")
        row["subject"] = (_clean_line(
            match.get("subject") if match else None)
            or "(no subject)")
        rows.append(row)
    needs = [r for r in rows if r["class"] == "needs-reply"]
    fyi = [r for r in rows if r["class"] == "FYI"]
    snoozed_rows = [r for r in rows if r["class"] == "snoozed"]
    partial = not listing.get("complete", True)
    return {"ok": True, "unread": len(stubs), "needs_reply": needs,
            "fyi": fyi, "snoozed": snoozed_rows, "rows": rows,
            "failed": failed, "partial": partial,
            "partial_text": (f"(Couldn't load the rest of your mail — "
                             f"showing {len(stubs)} of them"
                             f"{describe_partial(listing)}.)"
                             if partial else "")}


def get_email_triage(limit: int = 8) -> str:
    """What in the unread inbox needs a reply — the deterministic
    triage (Phase 14, 14a). Fetches the unread mail (same cap as
    unread_email), classifies each message needs-reply / FYI /
    snoozed by rule, and renders the counts plus one line per
    message with its class. A failed fetch is a failure sentence,
    never \"inbox zero\"; a successful empty fetch is inbox zero.
    Every read is announced in the turn (the count header names
    what was read); the rendered messages ride inside the
    untrusted envelope, like unread_email. The fetch + classify
    step is `triage_inbox`; this is its string render."""
    data = triage_inbox(limit)
    if not data.get("ok"):
        return data["error"]
    if data["unread"] == 0:
        return "No unread email — inbox zero."
    rows = data["rows"]
    needs = data["needs_reply"]
    fyi = data["fyi"]
    snoozed_rows = data["snoozed"]
    failed = data["failed"]
    # The count header stays outside the envelope (counts only,
    # no names — the unread_email precedent); the sender names
    # and bodies ride inside it.
    lines = [
        f"I read {len(rows) + failed} unread email"
        f"{'s' if (len(rows) + failed) != 1 else ''} — "
        f"{len(needs)} need{'s' if len(needs) == 1 else ''} a reply, "
        f"{len(fyi)} FYI, {len(snoozed_rows)} snoozed."
    ]
    body_lines: list[str] = []
    for row in rows:
        if row["class"] == "snoozed":
            body_lines.append(
                f"• {row['sender']} — {row['subject']} — snoozed")
            continue
        preview = _clean_line(
            row["body"] or row["snippet"] or "", cap=200)
        line = (f"• {row['sender']} — {row['subject']}"
                + (f" ({row['when']})" if row["when"] else "")
                + f" [id: {row['id']}] — {row['class']}")
        body_lines.append(line)
        if preview:
            body_lines.append(f"  {preview}")
    if body_lines:
        lines.append(injection.wrap_untrusted("email", "\n".join(body_lines)))
    if failed:
        lines.append(
            f"({failed} message{'s' if failed != 1 else ''} couldn't be loaded.)")
    if data["partial"]:
        lines.append(data["partial_text"])
    return "\n".join(lines)


# ----------------------------------------------------------------------
# Email snooze (Stage 0 features batch 2, item 20).
#
# Where snoozed mail lives: NOWHERE in Gmail. Snooze is a local
# record in data/email_snoozed.json — the message stays in the
# inbox on Google's side, unread and untouched, and only VYUK's
# own inbox surfaces (get_unread_email, recent_messages / the
# Inbox view) hide it while the snooze is active. How it comes
# back: expiry is checked at READ time, so a snooze whose time
# has passed is simply not hidden any more — no daemon, no
# re-delivery, nothing to go wrong while VYUK is closed. The
# snooze tool itself lists what's snoozed (empty message id) and
# brings one back early (message id, no until). Explicit search
# (search_email) still finds snoozed mail — searching for a mail
# is not the inbox, and hiding a search hit would be a lie.
# ----------------------------------------------------------------------

def _snooze_path(path=None):
    """The local snooze file (data/email_snoozed.json). Resolved
    lazily so importing this module never touches data/ — the
    feedback_report precedent."""
    if path is not None:
        return Path(path)
    from .config import DATA_DIR
    from .profiles import profile_store_path

    return profile_store_path(
        "email_snoozed.json",
        legacy=DATA_DIR / "email_snoozed.json")


def _load_snoozed(path=None):
    """Snooze rows as a list — [] when the file is absent or
    unreadable. Never raises: a broken snooze file must not sink
    the inbox."""
    try:
        rows = json.loads(
            Path(_snooze_path(path)).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(rows, list):
        return []
    return [r for r in rows
            if isinstance(r, dict) and r.get("message_id")]


def _save_snoozed(rows, path=None):
    """Atomic whole-store write (A3-atomic): mkstemp + os.replace,
    True only when the bytes landed. Callers check the return and
    report failure honestly."""
    target = Path(_snooze_path(path))
    tmp = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        import tempfile

        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=".email_snoozed-",
            suffix=".tmp")
        tmp = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(rows, indent=1))
        os.replace(tmp, target)
        return True
    except Exception:  # noqa: BLE001
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass
        return False


def _parse_snooze_until(value: str):
    """\"tomorrow\" / ISO date / ISO datetime → an aware local
    datetime, or None. A bare date means 09:00 that day; an empty
    value means tomorrow 09:00 (the default)."""
    now = datetime.datetime.now().astimezone()
    text = (value or "").strip().lower()
    if not text or text == "tomorrow":
        day = (now + datetime.timedelta(days=1)).date()
        return datetime.datetime(day.year, day.month, day.day,
                                 9, 0, tzinfo=_local_tz())
    try:
        day = datetime.date.fromisoformat(text[:10])
    except Exception:  # noqa: BLE001
        return None
    if len(text) <= 10:
        return datetime.datetime(day.year, day.month, day.day,
                                 9, 0, tzinfo=_local_tz())
    try:
        when = datetime.datetime.fromisoformat(
            text.replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=_local_tz())
    return when.astimezone(_local_tz())


def _active_snooze_ids(path=None):
    """Message ids whose snooze has not expired yet. Never raises
    — a broken store hides nothing, it never breaks the inbox."""
    try:
        now = datetime.datetime.now().astimezone()
        active = set()
        for row in _load_snoozed(path=path):
            until = _parse_snooze_until(str(row.get("snooze_until") or ""))
            if until is not None and until > now:
                active.add(str(row.get("message_id")))
        return active
    except Exception:  # noqa: BLE001
        return set()


def _list_snoozed(path=None):
    """Snoozed mail as plain text — what is snoozed, from whom,
    and when it comes back. Expired rows are shown as due back
    (they are already visible in the inbox again)."""
    rows = _load_snoozed(path=path)
    if not rows:
        return "No mail snoozed."
    now = datetime.datetime.now().astimezone()
    lines = [f"Snoozed mail ({len(rows)}):"]
    for row in rows:
        until = _parse_snooze_until(str(row.get("snooze_until") or ""))
        when = (f"{until:%d %b %H:%M}" if until is not None
                else "some time")
        due = "" if (until is not None and until > now) else " — due back"
        lines.append(
            f"• \"{_clean_line(row.get('subject')) or '(no subject)'}\" "
            f"from {_clean_line(row.get('sender')) or 'Unknown sender'} "
            f"— back {when}{due}")
    return "\n".join(lines)


def _unsnooze(message_id: str, path=None):
    """Removes one snooze record. True when a row was removed and
    the store saved; False when there was nothing to remove or the
    save failed."""
    rows = _load_snoozed(path=path)
    kept = [r for r in rows
            if str(r.get("message_id")) != str(message_id)]
    if len(kept) == len(rows):
        return False
    return _save_snoozed(kept, path=path)


def _fetch_message_meta(svc, message_id: str):
    """{subject, sender, thread_id} for one message, or None when
    Gmail can't show it — or {"__scope_error__": True} when the
    fetch was refused for a missing scope (B2: the caller must not
    report that as "I couldn't find that message")."""
    try:
        msg = (svc.users().messages().get(
            userId="me", id=message_id, format="metadata").execute())
    except Exception as e:  # noqa: BLE001
        if _is_scope_error(e):
            return {"__scope_error__": True}
        return None
    if not isinstance(msg, dict):
        return None
    payload = msg.get("payload")
    headers = payload.get("headers") \
        if isinstance(payload, dict) else []
    return {
        "subject": _clean_line(
            _decode_mime(_header(headers, "Subject")))
        or "(no subject)",
        "sender": _sender_name(_header(headers, "From")),
        "thread_id": _clean_line(msg.get("threadId"), cap=300),
    }


def snooze_email(message_id: str = "", until: str = "") -> str:
    """Snoozes one mail, lists snoozed mail, or brings one back
    early. With no message id it lists what's snoozed; with a
    message id and no ``until`` it snoozes until tomorrow 09:00 —
    unless the mail is already snoozed, in which case it brings
    it back now. ``until`` takes \"tomorrow\", an ISO date (09:00
    that day) or an ISO datetime. Free by design (app-state):
    the record lives only in VYUK's own data store, nothing is
    sent, deleted or changed in Gmail. Every failure is an
    _outcome.failed — a plain string would be read as success
    by the receipts while the mail was never snoozed (F-F501).
    The write is verified by re-read (A3-atomic + the record
    present after the save)."""
    from . import tool_outcome as _outcome  # R1b: seam wiring
    if not isinstance(message_id, str) \
            or not isinstance(until, str):
        return _outcome.failed(
            "I need the message id and the snooze time as text.",
            "bad snooze shape")
    message_id = message_id.strip()
    if not message_id:
        return _list_snoozed()
    if not (until or "").strip():
        rows = _load_snoozed()
        if any(str(r.get("message_id")) == message_id for r in rows):
            if _unsnooze(message_id):
                return ("That mail is back in your inbox now — "
                        "the snooze is off.")
            return _outcome.failed(
                "I couldn't lift that snooze just now — the "
                "snooze file wouldn't save.",
                "snooze store write failed")
    when = _parse_snooze_until(until)
    if when is not None and until.strip() \
            and when <= datetime.datetime.now().astimezone():
        return _outcome.failed(
            "That time is already past, so the mail would come "
            "straight back — give me a future time to snooze "
            "it until.", "snooze time in the past")
    if when is None:
        return _outcome.failed(
            "I couldn't understand that time — say \"tomorrow\", a "
            "date like 2026-11-23, or an ISO time.",
            "snooze time unparseable")
    svc, failure = _mail_read_service_or_failure("your mail")
    if svc is None:
        return _outcome.failed(failure, "gmail service unavailable")
    meta = _fetch_message_meta(svc, message_id)
    if meta is None:
        return _outcome.failed(
            "I couldn't find that message — check the message id.",
            "message not found")
    if meta.get("__scope_error__"):
        return _outcome.failed(
            _read_scope_missing_message("reading"), "scope missing")
    rows = _load_snoozed()
    now = datetime.datetime.now().astimezone()

    def _live(row):
        until = _parse_snooze_until(str(row.get("snooze_until") or ""))
        return until is not None and until > now

    # Prune expired rows and drop any old record for this message;
    # the new record below replaces it.
    rows = [r for r in rows
            if str(r.get("message_id")) != message_id and _live(r)]
    rows.append({
        "message_id": message_id,
        "thread_id": meta["thread_id"],
        "subject": meta["subject"],
        "sender": meta["sender"],
        "snoozed_at": now.isoformat(),
        "snooze_until": when.isoformat(),
    })
    if not _save_snoozed(rows):
        return _outcome.failed(
            "I couldn't save that snooze just now.",
            "snooze store write failed")
    check = _load_snoozed()
    if not any(str(r.get("message_id")) == message_id for r in check):
        return _outcome.failed(
            "The snooze didn't stick — the record isn't there.",
            "snooze unverified")
    return (f"Snoozed \"{meta['subject']}\" from {meta['sender']} "
            f"until {when:%d %b %H:%M}. It will be back in your "
            f"inbox then.")


_ATTACHMENT_MAX_BYTES = 25 * 1024 * 1024  # Gmail's own attachment ceiling


_MIME_EXTENSIONS = {
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        ".xlsx",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "text/plain": ".txt",
    "text/csv": ".csv",
}


def _human_size(num_bytes) -> str:
    """84 KB / 1.5 MB style sizes for result strings."""
    try:
        n = float(num_bytes or 0)
    except Exception:  # noqa: BLE001
        n = 0.0
    if n != n or n in (float("inf"), float("-inf")) or n < 0:
        n = 0.0
    if n < 1024:
        return f"{int(n)} B"
    for unit, factor in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= factor:
            text = f"{n / factor:.1f}".rstrip("0").rstrip(".")
            return f"{text} {unit}"
    return f"{int(n)} B"


def _collect_attachments(part: dict, out: list,
                         inline_out: list = None,
                         unavailable_out: list = None) -> None:
    """Walks a message payload's parts tree (multipart nesting can
    bury the real attachment several levels down) collecting every
    part that carries a filename and a downloadable body."""
    stack = [part]
    seen = 0
    while stack and seen < 10000:
        current = stack.pop()
        seen += 1
        if not isinstance(current, dict):
            continue
        body = current.get("body") or {}
        if not isinstance(body, dict):
            body = {}
        raw_filename = current.get("filename")
        filename = raw_filename.strip() \
            if isinstance(raw_filename, str) else ""
        disposition = ""
        headers = current.get("headers")
        for header in headers if isinstance(headers, list) else []:
            if isinstance(header, dict) and str(
                    header.get("name") or "").lower() \
                    == "content-disposition":
                value = header.get("value")
                disposition = value \
                    if isinstance(value, str) else ""
        if not filename and disposition:
            import re as _re
            match = _re.search(
                r'filename\*=(?:"([^"]+)"|([^;]+))',
                disposition, _re.IGNORECASE)
            encoded = False
            if match is None:
                match = _re.search(
                    r'filename=(?:"([^"]+)"|([^;]+))',
                    disposition, _re.IGNORECASE)
            else:
                encoded = True
            if match:
                filename = (match.group(1)
                            or match.group(2) or "").strip()
                if encoded and "''" in filename:
                    from urllib.parse import unquote
                    filename = unquote(
                        filename.split("''", 1)[1]).strip()
        inline = disposition.strip().lower().startswith("inline")
        attachment_id = body.get("attachmentId")
        if not isinstance(attachment_id, str) \
                or not attachment_id.strip():
            attachment_id = ""
        data_field = body.get("data")
        if not isinstance(data_field, str) or not data_field:
            data_field = ""
        if filename and not inline and not attachment_id \
                and not data_field \
                and unavailable_out is not None:
            unavailable_out.append({
                "filename": filename,
                "size": 0,
                "mime_type": str(current.get("mimeType") or "")
                .split(";")[0].strip(),
            })
        if filename and (attachment_id or data_field):
            raw_size = body.get("size")
            if isinstance(raw_size, str) \
                    and raw_size.strip().isdigit():
                raw_size = int(raw_size.strip())
            if isinstance(raw_size, bool) or not isinstance(
                    raw_size, (int, float)) \
                    or raw_size != raw_size \
                    or raw_size in (float("inf"), float("-inf")):
                size = 0
            else:
                size = int(raw_size)
            if size < 0:
                size = 0
            target = inline_out if inline else out
            if target is None:
                target = []
            target.append({
                "filename": filename,
                "attachment_id": attachment_id or "",
                "data": data_field or "",
                "size": size,
                "mime_type": str(current.get("mimeType") or "")
                .split(";")[0].strip(),
            })
        children = current.get("parts") or []
        if isinstance(children, list):
            stack.extend(reversed(children))


def _sanitise_filename(raw_name: str, mime_type: str = "") -> str:
    """Reduces an attachment's claimed filename to a safe plain name:
    no directories, no drive, no leading dots, no characters Windows
    or a shell would treat specially, at most 120 characters. A name
    that sanitises away to nothing becomes "attachment" plus the
    mime type's usual extension when that's known — the file the
    sender named is never allowed to choose where it lands."""
    import re

    name = "".join(
        ch for ch in str(raw_name or "")
        if ord(ch) >= 32 and not 127 <= ord(ch) <= 159
        and ch not in "\u202a\u202b\u202c\u202d\u202e"
                      "\u2066\u2067\u2068\u2069\u200b\ufeff")
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"^[A-Za-z]:", "", name)
    name = name.lstrip(". ").rstrip(". ")
    name = "".join(
        "_" if (ch in '<>:"/\\|?*' or ord(ch) < 32 or ord(ch) == 127)
        else ch
        for ch in name
    ).strip()
    if len(name) > 120:
        stem, dot, ext = name.rpartition(".")
        if dot and len(ext) <= 10:
            name = stem[:120 - len(ext) - 1] + "." + ext
        else:
            name = name[:120]
        name = name.rstrip(". ")
    if not name:
        name = "attachment" + _MIME_EXTENSIONS.get(
            (mime_type or "").lower(), "")
    stem = name.split(".")[0].upper()
    if stem in ("CON", "PRN", "AUX", "NUL") or (
            len(stem) == 4 and stem[:3] in ("COM", "LPT")
            and stem[3].isdigit()):
        name = "_" + name
    return name


def _attachment_listing(attachments: list) -> str:
    shown = attachments[:20]
    text = ", ".join(
        f"'{_clean_line(a['filename'])}' ({_human_size(a['size'])})"
        for a in shown)
    if len(attachments) > len(shown):
        text += f", and {len(attachments) - len(shown)} more"
    return text


def download_attachment(message_id: str = "", filename: str = "",
                        save_dir: str = "") -> str:
    """Downloads one attachment from one Gmail message to disk
    (v5.5). A READ — it resolves through the plain read path, so a
    read-only sign-in is all it needs, and its failures phrase
    through the same taxonomy as the other mail tools.

    ``filename`` picks among several attachments (case-insensitive;
    an exact match wins, a single substring match is enough);
    without one, a lone attachment is taken and several are listed
    back so the user can choose. Files land in ``save_dir`` (default
    ~/Downloads, created when missing) under a sanitised version of
    the sender's filename, never overwriting an existing file."""
    import base64

    if not isinstance(message_id, str) \
            or not isinstance(filename, str) \
            or not isinstance(save_dir, str):
        return ("I need the message id, filename and folder as "
                "text — check them and try again.")
    message_id = message_id.strip()
    if not message_id:
        return ("I need to know which email the attachment is on — "
                "give me its message id.")
    svc, failure = _mail_read_service_or_failure("your mail")
    if svc is None:
        return failure
    try:
        msg = (
            svc.users()
            .messages()
            .get(userId="me", id=message_id, format="full")
            .execute()
        )
    except Exception as e:  # noqa: BLE001 — B2: scope, not transient.
        _record_mail_egress(
            "to download an attachment from Gmail"
            "; the attempt did not succeed")
        if _is_scope_error(e):
            return _read_scope_missing_message("reading")
        return _google_api_failure(e, "your mail")
    _record_mail_egress(
        "to download an attachment from Gmail",
        bytes_band="unknown")
    attachments: list[dict] = []
    inline_parts: list[dict] = []
    unavailable_parts: list[dict] = []
    _collect_attachments((msg or {}).get("payload") or {},
                         attachments, inline_parts,
                         unavailable_parts)
    if not attachments and unavailable_parts:
        return (
            "That email lists "
            f"{_attachment_listing(unavailable_parts)} as "
            "attached, but Gmail returned no downloadable data "
            "for it, in a shape I cannot read, so I couldn't "
            "save anything — open the "
            "email in Gmail to get it.")
    if not attachments:
        if inline_parts:
            return (
                "That email has no downloadable attachments — "
                f"only {len(inline_parts)} inline "
                f"{'image' if len(inline_parts) == 1 else 'images'} "
                "shown in the message body.")
        return "That email doesn't have any attachments."
    wanted = filename.strip()
    chosen = None
    if wanted:
        exact = [a for a in attachments
                 if a["filename"].lower() == wanted.lower()]
        partial = [a for a in attachments
                   if wanted.lower() in a["filename"].lower()]
        ordinal_name, hash_mark, ordinal_text = wanted.rpartition(" #")
        if hash_mark and ordinal_text.isdigit() \
                and int(ordinal_text) >= 1:
            same_name = [a for a in attachments
                         if a["filename"].lower()
                         == ordinal_name.lower()]
            if len(same_name) > 1 \
                    and int(ordinal_text) <= len(same_name):
                chosen = same_name[int(ordinal_text) - 1]
                exact = [chosen]
                partial = [chosen]
        if chosen is not None:
            pass
        elif len(exact) == 1:
            chosen = exact[0]
        elif len(exact) > 1:
            return (
                f"That email has {len(exact)} attachments all called "
                f"'{_clean_line(wanted)}': "
                f"{_attachment_listing(exact)}. The name alone "
                f"cannot tell them apart — ask for "
                f"'{_clean_line(wanted)} #1', "
                f"'{_clean_line(wanted)} #2', and so on."
            )
        elif len(partial) > 1:
            return (
                f"'{_clean_line(wanted)}' matches more than one attachment on "
                f"that email: {_attachment_listing(attachments)}. "
                "Which one — give me the full name."
            )
        elif len(partial) == 1:
            chosen = partial[0]
        elif any(a["filename"].lower() == wanted.lower()
                 for a in inline_parts):
            return (
                f"'{_clean_line(wanted)}' is an inline image shown "
                "in that email's body, not a downloadable "
                f"attachment — the downloadable ones are "
                f"{_attachment_listing(attachments)}."
            )
        else:
            return (
                f"There's no attachment called '{_clean_line(wanted)}' on that "
                f"email — it has {_attachment_listing(attachments)}."
            )
    elif len(attachments) == 1:
        chosen = attachments[0]
    else:
        return (
            f"That email has {len(attachments)} attachments: "
            f"{_attachment_listing(attachments)}. "
            "Which one should I download?"
        )
    declared = chosen["size"]
    if declared and declared > _ATTACHMENT_MAX_BYTES:
        return (
            f"'{_clean_line(chosen['filename'])}' is {_human_size(declared)} — "
            "over the 25 MB attachment limit, so I didn't "
            "download it."
        )
    if chosen.get("attachment_id"):
        try:
            blob = (
                svc.users()
                .messages()
                .attachments()
                .get(userId="me", messageId=message_id,
                     id=chosen["attachment_id"])
                .execute()
            )
        except Exception as e:  # noqa: BLE001 — B2: scope, not transient.
            if _is_scope_error(e):
                return _read_scope_missing_message("reading")
            return f"Couldn't download that attachment just now ({_short(e)})."
        data_field = blob.get("data") if isinstance(blob, dict) else None
    else:
        data_field = chosen.get("data")
    if not isinstance(data_field, str):
        return ("Couldn't download that attachment just now — "
                "Gmail returned it in a shape I cannot read, "
                "so nothing was saved.")
    compact = "".join(data_field.split())
    if len(compact) > (_ATTACHMENT_MAX_BYTES * 4 // 3) + 8:
        return (
            f"'{_clean_line(chosen['filename'])}' came back "
            "larger than the 25 MB attachment limit, so I "
            "didn't save it.")
    try:
        raw = base64.b64decode(
            compact.translate(str.maketrans("-_", "+/"))
            + "=" * (-len(compact) % 4), validate=True)
    except Exception:  # noqa: BLE001
        return ("Couldn't download that attachment just now — "
                "the data Gmail returned was damaged, so "
                "nothing was saved.")
    if declared and len(raw) != declared:
        return (
            f"'{_clean_line(chosen['filename'])}' came back as "
            f"{_human_size(len(raw))} but Gmail listed it as "
            f"{_human_size(declared)}, so it looks incomplete "
            "and I did not save it.")
    if len(raw) > _ATTACHMENT_MAX_BYTES:
        return (
            f"'{_clean_line(chosen['filename'])}' is {_human_size(len(raw))} — "
            "over the 25 MB attachment limit, so I didn't save it."
        )
    if save_dir:
        directory = Path(save_dir).expanduser()
    else:
        directory = Path.home() / "Downloads"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        directory = directory.resolve()
    except Exception as e:  # noqa: BLE001
        return f"Couldn't save the attachment ({_short(e)})."
    safe_name = _sanitise_filename(chosen["filename"], chosen["mime_type"])
    stem, dot, ext = safe_name.rpartition(".")
    if dot:
        suffix = "." + ext
    else:
        stem, suffix = safe_name, ""
    target = directory / safe_name
    renamed = False
    counter = 2
    while True:
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                         0o600)
        except FileExistsError:
            renamed = True
            target = directory / f"{stem} ({counter}){suffix}"
            counter += 1
            if counter > 10000:
                return ("Couldn't save the attachment — too many "
                        "files with that name are already there.")
            continue
        except Exception as e:  # noqa: BLE001
            return f"Couldn't save the attachment ({_short(e)})."
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
        except Exception as e:  # noqa: BLE001
            try:
                target.unlink()
            except OSError:
                pass
            return f"Couldn't save the attachment ({_short(e)})."
        break
    _record_mail_egress(
        "to download an attachment from Gmail",
        bytes_band=("<1KB" if len(raw) < 1024 else
                    "1\u2013100KB" if len(raw) <= 100 * 1024
                    else ">100KB"))
    result = (
        f"Saved '{_clean_line(chosen['filename'])}' "
        f"({_human_size(len(raw))}) to {target}"
    )
    if target.suffix.lower() in (
            ".exe", ".bat", ".cmd", ".ps1", ".scr", ".msi",
            ".jar", ".com", ".vbs", ".js", ".hta", ".dll",
            ".lnk", ".url", ".iso", ".img", ".html", ".htm",
            ".svg", ".docm", ".xlsm", ".pptm", ".apk", ".dmg",
            ".pkg", ".sh", ".reg", ".wsf", ".jse", ".vbe",
            ".scf", ".inf", ".zip", ".rar", ".7z"):
        result += (
            " — that is a program file, so do not open it "
            "unless you were expecting it from this sender")
    if renamed:
        result += (
            f" — a file with that name was already there, so this "
            f"one is '{target.name}'"
        )
    # R1b: re-read the saved bytes — write_bytes returning does
    # not prove the file landed intact.
    from . import tool_outcome as _outcome  # R1b: seam wiring

    ok, evidence = _outcome.file_written(target, expected_bytes=raw)
    if not ok:
        return (f"Couldn't confirm the saved attachment: {evidence}.")
    return _outcome.verified(result + ".", evidence)


def _split_address_field(value):
    pieces = []
    current = []
    in_quote = False
    escaped = False
    depth = 0
    for ch in str(value or ""):
        if escaped:
            current.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_quote:
            current.append(ch)
            escaped = True
            continue
        if ch == '"':
            in_quote = not in_quote
            current.append(ch)
            continue
        if not in_quote and ch == "<":
            depth += 1
        elif not in_quote and ch == ">":
            depth = max(0, depth - 1)
        if not in_quote and depth == 0 and ch in ",;":
            pieces.append("".join(current))
            current = []
            continue
        current.append(ch)
    pieces.append("".join(current))
    return pieces


def _valid_address(addr):
    if not addr or len(addr) > 254 or addr.count("@") != 1:
        return False
    local, domain = addr.split("@")
    if not local or len(local) > 64:
        return False
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    allowed = set("abcdefghijklmnopqrstuvwxyz"
                  "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
                  "!#$%&'*+-/=?^_`{|}~.")
    if any(ch not in allowed for ch in local):
        return False
    labels = domain.split(".")
    if len(labels) < 2:
        return False
    for label in labels:
        if not label or len(label) > 63:
            return False
        if label.startswith("-") or label.endswith("-"):
            return False
        if any(not (ch.isascii() and (ch.isalnum() or ch == "-"))
               for ch in label):
            return False
    top = labels[-1]
    return len(top) >= 2 and top.isalpha() and top.isascii()


def _parse_address_field(value):
    addresses = []
    for piece in _split_address_field(value):
        piece = piece.strip()
        if not piece:
            continue
        if "<" not in piece and " " in piece:
            words = piece.split()
            if all("@" in word for word in words):
                for word in words:
                    if not _valid_address(word):
                        return None, word
                    addresses.append(word)
                continue
        _display, addr = parseaddr(piece)
        if not _valid_address(addr):
            return None, piece
        addresses.append(addr)
    return addresses, None


def _normalise_reply_ref(value):
    parts = str(value or "").split()
    if not parts or len(parts) > 20:
        return None
    normalised = []
    for part in parts:
        core = part[1:-1] if part.startswith("<") \
            and part.endswith(">") else part
        if not core or len(core) > 300 or "@" not in core \
                or any(ch in core for ch in '<>"()[]:;\\,'):
            return None
        ref = f"<{core}>"
        if ref not in normalised:
            normalised.append(ref)
    return " ".join(normalised)


def _outgoing_header_error(to, cc, subject, in_reply_to,
                           thread_id=""):
    for name, value in (("recipient", to), ("cc", cc),
                        ("subject", subject),
                        ("in_reply_to", in_reply_to),
                        ("thread_id", thread_id)):
        text = str(value or "")
        if any(ord(ch) < 32 or 127 <= ord(ch) <= 159
               or 0xD800 <= ord(ch) <= 0xDFFF
               or ch in "\u202a\u202b\u202c\u202d\u202e"
                        "\u2066\u2067\u2068\u2069\u200b\ufeff"
               for ch in text):
            return (f"That {name} contains a line break, control "
                    "or text-direction character, so I did not "
                    "send it - check it and try again.")
    thread_text = str(thread_id or "").strip()
    if thread_text and (len(thread_text) > 200 or any(
            not (ch.isascii() and (ch.isalnum() or ch in "_-"))
            for ch in thread_text)):
        return ("That thread_id is not a Gmail thread id, so I "
                "did not send it - check it and try again.")
    reply_ref = str(in_reply_to or "").strip()
    if reply_ref and _normalise_reply_ref(reply_ref) is None:
        return ("That in_reply_to is not a message id, so I did "
                "not send it - check it and try again.")
    for value in (to, cc):
        _addresses, bad = _parse_address_field(value)
        if bad is not None:
            return (f"'{bad}' is not an email address, so I "
                    "did not send it - resolve the name in "
                    "contacts first.")
    return None


def validate_outgoing_email(to, cc="", subject=""):
    return _outgoing_header_error(to, cc, subject, "")


def _is_ambiguous_send_error(exc) -> bool:
    status = getattr(getattr(exc, "resp", None), "status", None)
    if status is not None:
        return False
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    text = " ".join(str(arg) for arg in getattr(exc, "args", ())).lower()
    return any(marker in text for marker in (
        "timeout", "timed out", "connection reset",
        "connection aborted", "eof occurred", "broken pipe"))



def _email_recipients(to: str, cc: str) -> list:
    addresses = []
    seen = set()
    for value in (to, cc):
        parsed, _bad = _parse_address_field(value)
        for addr in parsed or []:
            key = addr.casefold()
            if key not in seen:
                seen.add(key)
                addresses.append(addr)
    return addresses


def _email_abuse_gate(recipients, subject, body):
    from . import abuse_guard as _ag
    from . import tool_outcome as _outcome
    reason, note = _ag.gate_outbound_message(
        recipients, subject, body)
    if reason is None:
        return None, ""
    kind = "needs reconfirm" if note else "abuse guardrail"
    return _outcome.failed(reason, kind), note


def _email_record_outbound(recipients, subject, body) -> None:
    try:
        from . import abuse_guard as _ag
        _ag.record_outbound_message(recipients, subject, body)
    except Exception:
        pass


_BODY_MAX_CHARS = 5_000_000


def secret_named_attachment(name) -> bool:
    lowered = str(name or "").lower().rstrip(". ")
    return (
        lowered in (
            "secrets.json", "secret.json", "token.json",
            "tokens.json", "auth.json", "wallet.dat",
            ".envrc")
        or lowered.startswith(
            ("password", "passwd", "secret", "token",
             "private"))
        or ".pem." in lowered
        or ".key." in lowered
        or ".kdbx." in lowered
        or lowered.endswith(
            (".envrc", "_token.json", "-token.json")))


def _outgoing_body_error(body):
    if len(body) > _BODY_MAX_CHARS:
        return ("That message is too long to send - keep it "
                "under 5 million characters and try again.")
    if any(ch == "\x00" or 0xD800 <= ord(ch) <= 0xDFFF
           or (ord(ch) < 32 and ch not in "\n\r\t")
           or 127 <= ord(ch) <= 159
           or ch in "\u202a\u202b\u202c\u202d\u202e"
                    "\u2066\u2067\u2068\u2069"
           for ch in body):
        return ("That message contains control characters that "
                "cannot go in an email, so I did not send it - "
                "check it and try again.")
    return None


def _send_email_locked(to: str = "", subject: str = "", body: str = "",
               thread_id: str = "", in_reply_to: str = "",
               attachments=None, cc: str = "",
               owner_typed: bool = False) -> str:
    """Sends an email through the user's Gmail (v5.2 — one of the
    two write tools).

    Gated twice, by design: the executor's human confirm gate
    (core/funnel/tools_registry.py) must approve the call, and the stored sign-in
    must carry the gmail.send scope — a read-only sign-in gets the
    scope sentence, never a false "not connected". ``thread_id`` +
    ``in_reply_to`` (the RFC message id being answered) make the
    send a threaded reply: the raw message carries the In-Reply-To /
    References headers and the request carries Gmail's threadId.
    ``attachments`` (R19-5, al1abb/invoify inspiration) is an
    optional list of file paths to attach (at most 5 files, each at
    most 25 MB — Gmail's own ceiling); each file is read and attached
    with its MIME type guessed from its extension (a .pdf attaches as
    application/pdf). A missing or unreadable attachment refuses the
    send before anything is mailed."""
    import base64
    import mimetypes
    from email.message import EmailMessage
    from pathlib import Path as _Path

    from . import tool_outcome as _outcome

    owner_typed = owner_typed is True
    if any(value is not None and not isinstance(value, str)
           for value in (to, cc, subject, thread_id, in_reply_to,
                         body)):
        return _outcome.failed(
            "I need the recipient, subject and message as text, "
            "so I did not send it - check them and try again.",
            "bad email field shape")
    to = (to or "").strip()
    cc = (cc or "").strip()
    subject = (subject or "").strip()
    thread_id = (thread_id or "").strip()
    in_reply_to = (in_reply_to or "").strip()
    body = body or ""
    if len(subject) > 2000:
        return _outcome.failed(
            "That subject is too long to send - keep it under "
            "2000 characters and try again.", "subject too long")
    if not to:
        return _outcome.failed(
            "I need an address to send that to — who should the "
            "email go to?", "no recipient")
    if not body.strip():
        return _outcome.failed(
            "That email has no message in it, so I did not send "
            "it - tell me what to write first.", "empty body")
    if len(to) > 10000 or len(cc) > 10000:
        return _outcome.failed(
            "That recipient list is too long to send - check "
            "it and try again.", "recipient list too long")
    body_error = _outgoing_body_error(body)
    if body_error is not None:
        return _outcome.failed(body_error, "bad email body")
    header_error = _outgoing_header_error(
        to, cc, subject, in_reply_to, thread_id)
    if header_error is not None:
        return _outcome.failed(header_error, "bad email header")
    from .privacy_copy import message_with_disclosure
    body = message_with_disclosure(body)
    recipients = _email_recipients(to, cc)
    if not owner_typed:
        refusal, _note = _email_abuse_gate(recipients, subject, body)
        if refusal is not None:
            return refusal
    attach_paths = []
    if attachments is not None:
        if isinstance(attachments, str):
            attachments = [attachments]
        if not isinstance(attachments, list):
            return _outcome.failed(
                "attachments must be a list of file paths.",
                "bad attachments")
        if len(attachments) > 5:
            return _outcome.failed(
                "at most 5 attachments per email.",
                "too many attachments")
        for item in attachments:
            if not isinstance(item, str) or not item.strip():
                return _outcome.failed(
                    "each attachment must be a file path.",
                    "bad attachment")
            path = _Path(item.strip()).expanduser()
            if any(ord(ch) < 32 or 127 <= ord(ch) <= 159
                   or ch in "\u202a\u202b\u202c\u202d\u202e"
                            "\u2066\u2067\u2068\u2069"
                            "\u200b\ufeff"
                   for ch in path.name) or ":" in path.name:
                return _outcome.failed(
                    "could not attach that file - its name "
                    "contains a line break, control character "
                    "or alternate-stream colon, so I did not "
                    "send it.", "bad attachment name")
            try:
                canonical = str(path.resolve())
            except OSError:
                canonical = str(path)
            if any(str(existing.resolve()) == canonical
                   for existing in attach_paths):
                return _outcome.failed(
                    "could not attach %s twice - it is already "
                    "attached, so I did not send it."
                    % _clean_line(path.name), "duplicate attachment")
            from .funnel.tools_gate_paths import _is_protected_path
            secret_named = secret_named_attachment(path.name)
            if secret_named or _is_protected_path(str(path)):
                return _outcome.failed(
                    "I won't attach %s — that is a protected "
                    "credential or key file, and emailing it "
                    "would hand the secret to the recipient."
                    % path.name, "protected attachment")
            if not path.is_file():
                return _outcome.failed(
                    "could not attach %s — no such file."
                    % item.strip(), "attachment missing")
            try:
                size = path.stat().st_size
            except OSError:
                return _outcome.failed(
                    "could not attach %s — it could not be read."
                    % item.strip(), "attachment unreadable")
            if size > _ATTACHMENT_MAX_BYTES:
                return _outcome.failed(
                    "could not attach %s — it is larger than"
                    " Gmail's 25 MB attachment ceiling."
                    % item.strip(), "attachment too large")
            attach_paths.append(path)
        if sum(p.stat().st_size for p in attach_paths) \
                > _ATTACHMENT_MAX_BYTES:
            return _outcome.failed(
                "those attachments together are larger than "
                "Gmail's 25 MB ceiling - send fewer or "
                "smaller files.", "attachments too large")
    svc, failure = _write_service_or_failure(
        "gmail", "your mail", GMAIL_SEND_SCOPE, "sending")
    if svc is None:
        # B7 (F-F501): no mail was sent — the service could not be
        # built — so the verdict is failed, not a plain string the
        # receipts would read "succeeded", as create_event already
        # does for its service-unavailable path.
        from . import tool_outcome as _outcome  # R1b: seam wiring
        return _outcome.failed(failure, "gmail service unavailable")
    message = EmailMessage()
    message["To"] = to
    if cc:
        message["Cc"] = cc
    message["Subject"] = subject
    if in_reply_to:
        reply_ref = _normalise_reply_ref(in_reply_to)
        message["In-Reply-To"] = reply_ref.split()[-1]
        message["References"] = reply_ref
    message.set_content(body)
    total_bytes = 0
    for path in attach_paths:
        try:
            with path.open("rb") as handle:
                data = handle.read(_ATTACHMENT_MAX_BYTES + 1)
        except OSError as exc:
            return _outcome.failed(
                "could not attach %s (%s)." % (path, exc),
                "attachment unreadable")
        total_bytes += len(data)
        if total_bytes > _ATTACHMENT_MAX_BYTES:
            return _outcome.failed(
                "those attachments together are larger than "
                "Gmail's 25 MB ceiling - send fewer or "
                "smaller files.", "attachments too large")
        mime, _encoding = mimetypes.guess_type(str(path))
        if mime is None:
            mime = "application/octet-stream"
        maintype, _, subtype = mime.partition("/")
        message.add_attachment(data, maintype=maintype or "application",
                               subtype=subtype or "octet-stream",
                               filename=path.name)
    payload = {
        "raw": base64.urlsafe_b64encode(
            message.as_bytes()).decode("ascii")
    }
    if len(payload["raw"]) > _ATTACHMENT_MAX_BYTES:
        return _outcome.failed(
            "that email is larger than Gmail's 25 MB ceiling "
            "once the message and attachments are encoded - "
            "send fewer or smaller files, or a shorter message.",
            "message too large")
    if thread_id:
        payload["threadId"] = thread_id
    # Phase 14f (F-F501, same rule as snooze_mail above): the send
    # failure is an _outcome.failed, not a plain string — a plain
    # string would be read as success by the receipts while the
    # mail was never sent, and the GUI compose drawer (which
    # already checks outcome_kind == "failed") would close the
    # drawer and toast the failure as if it were sent. The
    # unwrapped string is identical, so the brain sees the same
    # sentence; only the machine-readable verdict changes.
    from . import tool_outcome as _outcome
    try:
        sent = svc.users().messages().send(
            userId="me", body=payload).execute()
    except Exception as e:  # noqa: BLE001 — B7 (F-F501): a failed
        # send must be an _outcome.failed, never a plain string
        # the receipts would audit as success.
        from . import tool_outcome as _outcome  # R1b: seam wiring
        if _is_scope_error(e):
            return _outcome.failed(
                _scope_missing_message("sending"), "scope missing")
        if _is_ambiguous_send_error(e):
            if not owner_typed:
                _email_record_outbound(recipients, subject, body)
            return _outcome.unverified(
                "The connection dropped while sending, so that "
                "email may have been sent - check your Sent "
                "folder before sending it again, or it could "
                f"go twice. ({_short(e)})",
                "send outcome unknown")
        return _outcome.failed(
            f"Couldn't send that email just now ({_short(e)}).",
            "send failed")
    # Phase 18 §1 (D-LED-1): the email left the machine — one
    # ledger entry. The purpose names the approval, never the
    # recipient or subject: the ledger says THAT mail left, not
    # what it said (the redacted audit record has the rest).
    try:
        from . import privacy_copy as _pc
        from . import record_family as _rf

        _rf.record_egress(
            "google-gmail", "email", purpose="you approved it",
            bytes_band=_pc.egress_bytes_band(
                len(payload["raw"]) * 3 // 4))
    except Exception:  # noqa: BLE001 — ledger never breaks a send
        pass
    if not owner_typed:
        _email_record_outbound(recipients, subject, body)
    mid = _response_field(sent, "id")
    if not mid:
        return _outcome.unverified(
            "Gmail answered without a message id, so that email "
            "may have been sent but I cannot confirm it - check "
            "your Sent folder before sending it again, or it "
            "could go twice.", "send outcome unknown")
    result = (f"Email sent to {_clean_line(to)}"
              + (f", copied to {_clean_line(cc)}" if cc else "")
              + f" — '{_clean_line(subject, cap=120) or '(no subject)'}'"
              f" (Gmail message id {mid})")
    returned_thread = _response_field(sent, "threadId")
    if thread_id and returned_thread \
            and returned_thread != thread_id:
        result += (" (Gmail put it in a different thread than "
                   "the one named, so it may show as a new "
                   "conversation)")
    elif thread_id and in_reply_to:
        result += " as a threaded reply"
    elif thread_id or in_reply_to:
        result += (" (only half the threading details were given, "
                   "so it may land as a new conversation)")
    return result + "."


def send_email(to: str = "", subject: str = "", body: str = "",
               thread_id: str = "", in_reply_to: str = "",
               attachments=None, cc: str = "",
               owner_typed: bool = False) -> str:
    with _SEND_LOCK:
        return _send_email_locked(
            to, subject, body, thread_id, in_reply_to,
            attachments, cc, owner_typed)


def save_email_draft(to: str = "", subject: str = "", body: str = "",
                     thread_id: str = "", in_reply_to: str = "",
                     cc: str = "") -> str:
    """Saves a Gmail draft (Phase 14, 14a — D14-1: Gmail drafts,
    so the user can see and edit the draft from any device and an
    interrupted reply chain resumes from a real draft). A draft is
    NOT a send: nothing leaves the machine until the user sends
    it from Gmail (or VYUK sends it with send_email, confirm-gated
    as always). Requires the gmail.compose scope — drafts.create
    accepts only compose / modify / full mail, never gmail.send
    alone (D-A42) — so a sign-in without it gets the scope
    sentence, never a false \"not connected\". ``thread_id`` +
    ``in_reply_to`` make the draft a threaded reply, like
    send_email. A failure is an _outcome.failed (the F-F501 rule),
    never a plain string a receipt could read as success."""
    import base64
    from email.message import EmailMessage

    from . import tool_outcome as _outcome

    if any(value is not None and not isinstance(value, str)
           for value in (to, cc, subject, thread_id, in_reply_to,
                         body)):
        return _outcome.failed(
            "I need the recipient, subject and message as text, "
            "so I did not save that draft - check them and try "
            "again.", "bad email field shape")
    to = (to or "").strip()
    cc = (cc or "").strip()
    subject = (subject or "").strip()
    thread_id = (thread_id or "").strip()
    in_reply_to = (in_reply_to or "").strip()
    body = body or ""
    if len(subject) > 2000:
        return _outcome.failed(
            "That subject is too long for a draft - keep it "
            "under 2000 characters and try again.",
            "subject too long")
    if not to:
        return _outcome.failed(
            "I need an address to save that draft for — who "
            "should the email go to?", "no recipient")
    if len(to) > 10000 or len(cc) > 10000:
        return _outcome.failed(
            "That recipient list is too long for a draft - "
            "check it and try again.",
            "recipient list too long")
    body_error = _outgoing_body_error(body)
    if body_error is not None:
        return _outcome.failed(
            body_error.replace(
                "send it", "save that draft").replace(
                "too long to send", "too long for a draft"),
            "bad email body")
    header_error = _outgoing_header_error(
        to, cc, subject, in_reply_to, thread_id)
    if header_error is not None:
        return _outcome.failed(header_error, "bad email header")
    from .privacy_copy import message_with_disclosure
    body = message_with_disclosure(body)
    svc, failure = _write_service_or_failure(
        "gmail", "your mail", GMAIL_COMPOSE_SCOPE, "saving a draft")
    if svc is None:
        return _outcome.failed(
            failure, "gmail service unavailable")
    message = EmailMessage()
    message["To"] = to
    if cc:
        message["Cc"] = cc
    message["Subject"] = subject
    if in_reply_to:
        reply_ref = _normalise_reply_ref(in_reply_to)
        message["In-Reply-To"] = reply_ref.split()[-1]
        message["References"] = reply_ref
    message.set_content(body)
    payload = {
        "message": {
            "raw": base64.urlsafe_b64encode(
                message.as_bytes()).decode("ascii")
        }
    }
    if len(payload["message"]["raw"]) > _ATTACHMENT_MAX_BYTES:
        return _outcome.failed(
            "that draft is larger than Gmail's 25 MB ceiling "
            "once encoded - shorten the message and try again.",
            "draft too large")
    if thread_id:
        payload["message"]["threadId"] = thread_id
    from . import tool_outcome as _outcome
    try:
        draft = svc.users().drafts().create(
            userId="me", body=payload).execute()
    except Exception as e:  # noqa: BLE001
        _record_mail_egress(
            "to save a draft in Gmail"
            "; the attempt did not succeed",
            what="email")
        if _is_scope_error(e):
            return _outcome.failed(
                _scope_missing_message("saving a draft"),
                "scope missing")
        if _is_ambiguous_send_error(e):
            return _outcome.unverified(
                "The connection dropped while saving that "
                "draft, so it may have been saved - check "
                "your Gmail drafts before saving it again, "
                f"or there could be two. ({_short(e)})",
                "draft save outcome unknown")
        return _outcome.failed(
            f"Couldn't save that draft just now ({_short(e)}).",
            "gmail draft save failed")
    try:
        from . import privacy_copy as _pc

        _band = _pc.egress_bytes_band(
            len(payload["message"]["raw"]) * 3 // 4)
    except Exception:
        _band = "unknown"
    _record_mail_egress(
        "to save a draft in Gmail", what="email",
        bytes_band=_band)
    did = _response_field(draft, "id")
    if not did:
        return _outcome.unverified(
            "Gmail answered without a draft id, so that draft "
            "may have been saved but I cannot confirm it - "
            "check your Gmail drafts before saving it again, "
            "or there could be two.", "draft save outcome unknown")
    result = (f"Draft saved to {_clean_line(to)} — "
              f"'{_clean_line(subject, cap=120) or '(no subject)'}'"
              f" (Gmail draft id {did})")
    draft_message = draft.get("message") \
        if isinstance(draft, dict) else None
    returned_thread = _response_field(draft_message, "threadId")
    if thread_id and returned_thread \
            and returned_thread != thread_id:
        result += (" (Gmail put it in a different thread than "
                   "the one named, so it may show as a new "
                   "conversation)")
    elif thread_id and in_reply_to:
        result += " as a threaded reply draft"
    elif thread_id or in_reply_to:
        result += (" (only half the threading details were given, "
                   "so it may land as a new conversation)")
    return result + ". You can edit and send it from Gmail."
