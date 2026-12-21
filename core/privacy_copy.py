"""The privacy copy, in one place (loophole batch 8: L-31, L-32).

Every user-facing sentence about what leaves this PC lives here
as a named constant, and every surface that states it — the
wizard feature card, the sidebar privacy card, the Settings
privacy promise, the Your-world card, the Memory page subtitle,
the wizard name page, the wizard Google-services page, the
Google-connect verdict — reads its sentence from here through
``gui_facade`` (gui never imports core directly). One wording,
one place: the copy cannot drift apart again.

What is actually true (established by reading the code, not by
assertion):

* Stored on this device: settings, memories, notes, milestones,
  tokens, keys, receipts, the cost ledger. They live in VYUK's
  data folder and nowhere else.
* A cloud turn sends your words to the cloud brain to be
  understood, together with memory facts: pinned and recent
  facts in the session-start block
  (``core/voice/live_client_lifecycle.py`` ``_build_live_prompt``
  appends ``memory_store.get_memory_context_prompt()``), then
  facts matching the turn's words in the cloud text refresh
  (``core/voice/cloud_text_turn.py``, relevant_only), the
  continuity digest,
  and anything you asked her to read in that turn (screen, file,
  mail, calendar, clipboard — tool results reach the brain as
  data). Your name travels the same way whenever she needs it
  to greet you or brief you.
* With the local brain, your voice stays on this PC: speech is
  recognised on-device and no audio or words go to a cloud
  brain to think. (Mail and calendar still live at Google and
  are read from there; anything you ask her to send still goes
  where you send it.)
* Sending mail or adding an event needs your approval each
  time. The approval happens in the popup, or by voice in a
  session you have proved — the batch-4 lock: a spoken yes in
  an unproven session approves nothing (``core/funnel/
  tools_gate.py`` ``voice_confirm_allowed``; the Privacy card
  explains the three ways to prove a session). There is no
  voiceprint; "you have proved" is the honest form of "your OK".

The banned phrases are the wordings this batch removed; the
repro and the suite grep the tree for them so none can return.
"""

# The one approval route, shared by every surface that promises
# an approval (Your-world card, wizard Google-services page,
# Google-connect verdict). One fragment, so the three wordings
# cannot drift apart again.
APPROVAL_ROUTE = "in the popup, or by voice in a session you have proved"

# L-32: the Google-connect verdict (core/google_services_token.py
# _CONNECTED_OK). The connection itself already happens on
# screen — the OAuth flow opens the browser and you approve at
# Google — so the verdict promises nothing about the connection;
# it names the approval route for what comes after it.
# Phase 14 (14a, 2026-12-05): the owner reversed the
# gmail.readonly exclusion — mail reading is in the default
# scope set now, lawful in Testing for listed test users; the
# verdict says so and names the public gate (verification)
# instead of claiming mail reading is not part of the product.
CONNECTED_OK = (
    "Connected to Google — VYUK can now read your calendar and "
    "mail, and send mail. Sending mail or adding events needs your approval "
    "each time — " + APPROVAL_ROUTE + ". Mail reading works while the app "
    "is in Testing — public release needs Google verification first."
)

# L-31: the wizard feature card ("Private by design"). True for
# every brain choice: local, Gemini cloud, Groq cloud. The old
# line ("With the built-in brain, your voice and data never leave
# this PC") was shown to cloud-brain users too, and "your data"
# was overbroad even for the local brain (mail and calendar live
# at Google).
FEATURE_CARD_PRIVATE = (
    "With the local brain, your voice stays on this PC. "
    "With a cloud brain, your words go to that cloud to be "
    "understood — and nowhere else."
)

# L-31: the sidebar privacy card and the Settings privacy
# promise (the same sentence in both places). Memory is stored
# locally; the qualification is the part the old line hid.
# Tier 4: the mic sentence is qualified — with wake-word
# listening enabled the mic is on continuously in the background
# (core/voice/wake_word.py background listener), listening
# BEFORE the user talks to VYUK. Wake is opt-in (off until the
# owner enables it), so the old unconditional sentence was true
# in the default configuration but false in a real configured
# state.
PRIVACY_PROMISE = (
    "Memory is stored on this device. In a cloud turn, memory "
    "facts go to the cloud brain with your words: pinned and "
    "recent facts when the session starts, then facts matching "
    "what you said. With wake-word listening off, the mic is "
    "off until you talk to VYUK."
)

# L-31 + L-32: the Settings "Your world" card. Calendar and
# mail live at Google (the old "everything stays on this
# device" was false the moment the account is connected); the
# approval route replaces "approve it in a popup" (a spoken yes
# in a proved session approves too — batch 4).
# Commercial Phase 0 (2026-12-02): mail reading was NOT part of
# the free product — the $0 scope set dropped gmail.readonly
# (RESTRICTED, paid CASA), so the card said so plainly instead
# of promising it. Commercial Phase 1 (2026-12-03): the one-tap
# sign-in with VYUK's own Google app is here — Connect Google
# below signs in once for the calendar and mail sending. With
# your own project (Advanced below), mail reading works — the
# Advanced section says that, so the main card is the $0 truth
# and the exception is labelled. Phase 14 (14a, 2026-12-05):
# the owner reversed the exclusion — mail reading is in the
# default set now, in Testing; the card says so and names the
# public gate (verification) instead of the old exclusion.
WORLD_CARD = (
    "Connect your Google account so VYUK knows your day — lectures, "
    "deadlines and calendar. She reads your calendar and mail, and she can "
    "send an email or add an event only after you approve "
    "it — " + APPROVAL_ROUTE + ". She can never delete your mail. "
    "Mail reading works while the app is in Testing: she can read, "
    "search and triage your mail and save drafts. Public release "
    "needs Google verification first. Connect Google below signs you in once "
    "with VYUK's own Google app — no codes to paste. Sign-in "
    "happens in your browser; your calendar and mail live at Google."
)

# L-31: the Memory page subtitle. "Stored only on this device"
# is true of the storage; the qualification says what a cloud
# turn does with the stored facts. LENGTH BUDGET: the subtitle
# QLabel in _page_shell does NOT wrap, so its sizeHint is the
# full unwrapped text width and sets the page's minimum width —
# the 146-char first draft stretched the Memory page past the
# 908px window and clipped the rightmost web-graph labels
# (r3ef202 pixel leg). Keep this under ~90 chars so the page
# keeps its 908px geometry; the full promise lives on the
# sidebar card and the Settings privacy promise.
MEMORY_PAGE_SUBTITLE = (
    "Facts VYUK remembers about you — stored on this device; "
    "cloud turns send some with your words."
)

# L-31: the wizard name page. The name is stored locally, but
# "never shares it anywhere" was false: it rides the memory
# block and the briefing tool result in a cloud turn.
NAME_PAGE_SUBTITLE = (
    "Your name is how she greets you on Home and in your morning "
    "briefing. It is stored on this device — in a cloud turn it "
    "goes to the cloud brain with your words, with the other "
    "pinned memory facts."
)

# L-32: the wizard Google-services page. "Only ever on your
# say-so" hid who can say so; the approval route says it.
# Phase 14 (14a, 2026-12-05): mail reading is in the default
# set now (Testing) — the subtitle promises the day AND the
# mail, with the public gate named.
GOOGLE_SERVICES_SUBTITLE = (
    "Connect Google once and your first briefing knows your "
    "day — today's schedule and what's coming up. Mail reading "
    "works while the app is in Testing: she reads your mail and calendar and "
    "sends mail only when you approve it — " + APPROVAL_ROUTE + "."
)

# Commercial Phase 0 (2026-12-02): the Home MESSAGES glance.
# When Google is not connected it used to say "Nothing unread."
# — which reads as "checked, zero", a fake status. Phase 14
# (14a): mail reading is part of VYUK now (Testing) — the
# glance says so and points at Connect instead of claiming
# mail reading is not part of VYUK at all.
MAIL_NOT_INCLUDED = (
    "Mail reading isn't switched on yet — connect Google and she "
    "can read, search and triage your mail. She reads your calendar, "
    "and sends mail only when you approve it."
)

# Phase 18 (trust core): the privacy ledger's sentence table.
# One wording, one place — the same discipline as the copy above.
# The ledger never carries free text from callers: a caller passes
# a (destination, what) enum pair and the sentence is rendered
# from these tables. A destination/what outside the tables renders
# as UNLABELLED_EGRESS (loud, never silent) and the suite fails
# on it — an unlabelled egress is a bug, not a quiet row.
# Destinations are hosts/services, never URLs: a URL path or query
# string is a leak channel, so no caller may pass one (the
# renderer refuses any destination containing "/" or "?").
EGRESS_DESTINATIONS = frozenset({
    "gemini-cloud", "groq-cloud", "google-gmail", "google-calendar",
    "google-auth", "gemini-vision", "update-feed", "diagnostics",
    "key-test", "private",
})
EGRESS_WHAT = frozenset({
    "words", "words+memory-context", "screenshot", "email",
    "calendar-event", "token-refresh", "page-fetch", "update-check",
    "diagnostics", "key-test", "private-turn", "voice",
})
# "byok:<provider>" destinations (Phase 11 providers) are valid
# too — the provider name is the registry's key, never a URL.
# Validated by is_known_egress_destination below, not by the set.
EGRESS_DESTINATION_LABELS = {
    "gemini-cloud": "Gemini",
    "groq-cloud": "Groq",
    "google-gmail": "Gmail",
    "google-calendar": "Google Calendar",
    "google-auth": "Google sign-in",
    "gemini-vision": "Gemini (vision)",
    "update-feed": "the update feed",
    "diagnostics": "VYUK support (diagnostics)",
    "key-test": "the key test",
    "private": "a private turn",
}
EGRESS_WHAT_LABELS = {
    "words": "your words",
    "words+memory-context": (
        "your words + memory facts (pinned, recent, and "
        "matching ones)"),
    "screenshot": "1 screenshot",
    "email": "an email",
    "calendar-event": "a calendar event",
    "token-refresh": "a sign-in refresh",
    "page-fetch": "a page fetch",
    "update-check": "an update check",
    "diagnostics": "a diagnostics report",
    "key-test": "a key test",
    "private-turn": "a private turn",
    "voice": "your voice",
}
EGRESS_BYTES_BANDS = ("<1KB", "1–100KB", ">100KB", "unknown")

UNLABELLED_EGRESS = "Sent something somewhere (unlabelled)"

# D-LED-4: the private-turn line. A private turn writes no audit
# record and no egress payload — but the ledger must not let that
# read as "nothing left the machine". One line per private session,
# with no payload detail, written when the first egress of a
# private session happens.
PRIVATE_TURN_LINE = "Private turn — not recorded, by your choice."

# D-EXP-1 (§5e): the no-account promise, and what it does NOT mean,
# stated next to it — the sentence is only true with the limit.
DATA_IS_A_FOLDER = (
    "Your data is a folder; copy it and you keep everything. "
    "Copying the folder copies your memories and settings. It does "
    "not copy your Google sign-in — you sign in again on the new "
    "PC — and it does not copy your keys unless you export them "
    "separately."
)

# §5b (N-1): the single-OAuth-client dependency, disclosed in one
# sentence on the privacy screen and in first-run copy — never
# discovered by the user when it breaks.
#
# Brain track Phase 3 (3c) — beta notice: on the free tier Google
# may use prompts to improve its products (Gemini API terms,
# verified 2026-10-18 — see GEMINI_PRIVACY_ROW "stored" below).
# One sentence, shared: FREE_TIER_PROMPT_USE_NOTICE is the
# constant the cap screen reuses when Phase 2 builds it, and
# FREE_CLOUD_NOT_GUARANTEED carries it so the privacy screen /
# first-run copy (GEMINI_PRIVACY_ROW "cost") says it today.
FREE_TIER_PROMPT_USE_NOTICE = (
    "On the free tier, Google may use your prompts to improve "
    "its products."
)
FREE_CLOUD_NOT_GUARANTEED = (
    "The free cloud brain signs in through VYUK's one Google app — "
    "if Google ever disables it, the free cloud brain stops and "
    "VYUK keeps working on the local brain. The free cloud brain "
    "is not guaranteed. " + FREE_TIER_PROMPT_USE_NOTICE
)

# Brain track Phase 4 (4a-ii): the paid-tier twin of
# FREE_CLOUD_NOT_GUARANTEED. Once billing is on for the project,
# two things change: the brain is a paid quota, not a free
# allowance — so no sentence may name the free tier — and the
# prompt-use notice drops, because a Google account with billing
# turned on is never used that way (the onboarding tier hint
# already says so, gui/onboarding_pages.py). The single-app
# dependency stays: billing does not buy a second Google app.
# The paid prompt-use behaviour is re-verified in launch week
# (Phase 4c); this wording states the rule the onboarding copy
# already states, it does not invent a new one.
PAID_CLOUD_NOT_GUARANTEED = (
    "The cloud brain signs in through VYUK's one Google app — "
    "if Google ever disables it, the cloud brain stops and "
    "VYUK keeps working on the local brain. The cloud brain "
    "is not guaranteed. With billing turned on, Google does not "
    "use your prompts to improve its products."
)


def gemini_cloud_disclosure(billing_mode=None) -> str:
    """The one-sentence cloud-brain disclosure for the Gemini
    row: FREE_CLOUD_NOT_GUARANTEED while billing is off,
    PAID_CLOUD_NOT_GUARANTEED once it is on. ``billing_mode``
    None reads the VYUK_BILLING_MODE flag at call time, so
    flipping the env swaps the disclosure with no code change.
    Lazy import: this module is imported early and widely, and
    the flag reader must not become a hard dependency."""
    from .brain.cloud_failure import (  # noqa: PLC0415
        is_paid_billing as _is_paid_billing)
    if _is_paid_billing(billing_mode):
        return PAID_CLOUD_NOT_GUARANTEED
    return FREE_CLOUD_NOT_GUARANTEED


def gemini_privacy_row(billing_mode=None) -> dict:
    """The Gemini privacy row, for the current billing mode: a
    copy of GEMINI_PRIVACY_ROW while billing is off; the paid
    variant once it is on — display drops "(free, …)", cost
    names paid billing, and the stored line drops the free-tier
    prompt-use clause (paid-tier words are not used to improve
    Google's products). The retention figures are the same
    terms the free row cites; only the prompt-use clause
    changes. ``billing_mode`` None reads the flag at call time."""
    row = dict(GEMINI_PRIVACY_ROW)
    from .brain.cloud_failure import (  # noqa: PLC0415
        is_paid_billing as _is_paid_billing)
    if not _is_paid_billing(billing_mode):
        return row
    row["display"] = "Gemini (via VYUK's sign-in)"
    row["cost"] = ("paid — billed to VYUK's Google project, via "
                   "VYUK's sign-in. " + PAID_CLOUD_NOT_GUARANTEED)
    row["stored"] = ("Google says (Gemini API terms, verified "
                     "2026-10-18): 55 days for abuse monitoring; "
                     "paid-tier words are not used to improve "
                     "Google's products; Live session state up to "
                     "24 hours.")
    return row


def is_known_egress_destination(destination) -> bool:
    """True for a ledger destination the sentence table can name:
    a fixed enum, or "byok:<provider>" with a non-empty provider
    name. A URL ("/" or "?" present) is never a destination."""
    dest = str(destination or "").strip()
    if not dest or "/" in dest or "?" in dest:
        return False
    if dest in EGRESS_DESTINATIONS:
        return True
    if dest.startswith("byok:"):
        return bool(dest[len("byok:"):].strip())
    return False


def is_known_egress_what(what) -> bool:
    """True for a ledger payload kind the sentence table can name."""
    return str(what or "").strip() in EGRESS_WHAT


def ledger_sentence(destination, what, when="", purpose="") -> str:
    """One plain-language ledger sentence for an egress entry.
    Unknown enums render LOUD (UNLABELLED_EGRESS) — the caller
    that produced them is a bug, and the view must say so rather
    than invent a label. The private-turn line is its own
    sentence: it names no payload, by design."""
    if str(destination or "").strip() == "private" \
            or str(what or "").strip() == "private-turn":
        return PRIVATE_TURN_LINE
    if not is_known_egress_destination(destination) \
            or not is_known_egress_what(what):
        stamp = (" at %s" % str(when).strip()) if str(when or "").strip() \
            else ""
        return "%s%s — unlabelled egress, please report this." % (
            UNLABELLED_EGRESS, stamp)
    dest = str(destination).strip()
    if dest.startswith("byok:"):
        dest_label = "your %s key's provider" % dest[len("byok:"):]
    else:
        dest_label = EGRESS_DESTINATION_LABELS[dest]
    text = "Sent %s to %s" % (EGRESS_WHAT_LABELS[str(what).strip()],
                              dest_label)
    if str(when or "").strip():
        text += " at %s" % str(when).strip()
    if str(purpose or "").strip():
        text += " — %s" % str(purpose).strip()
    return text


def egress_bytes_band(n_chars) -> str:
    """A size band for an egress payload, never an exact count of
    sensitive payloads (exact byte counts would let the ledger
    fingerprint content)."""
    try:
        n = int(n_chars)
    except (TypeError, ValueError):
        return "unknown"
    if n < 1024:
        return "<1KB"
    if n <= 100 * 1024:
        return "1–100KB"
    return ">100KB"


# Phrases no user-facing copy may carry any more — the exact
# false claims this batch removed. (Deliberately the full
# claims, not bare substrings: "Keys and secrets ... never
# leave this PC in a file" in gui/window_shell_settingsio.py is
# TRUE — the export file excludes them — and stays.) The repro
# and the suite grep the tree for these (privacy_copy itself is
# exempt — it names them here so the check can list them).
BANNED_PHRASES = (
    "your voice and data never leave this PC",
    "never shares it anywhere",
    "everything stays on this device",
    "only with your OK each time",
    "only ever on your say-so",
    # Phase 18 (§2, R-VOICEPRINT): no voiceprint engine ships, so
    # no copy may imply voice verification exists. The
    # session-provenance lock is the honest check; "you have
    # proved" is its honest form (see the module docstring).
    "voice-verified",
    "voice verified",
)

# Phase 19 item 4 — AI disclosure (R-19-4b: draft wording, owner to
# approve; R-19-4a: a flow that hides the disclosure is refused, not
# auto-prefixed). One disclosure text, one composition point: every
# seam that calls or messages a real person composes from here, so no
# seam writes its own wording. The disclosure is the FIRST thing the
# other person hears or reads, every time, no exceptions, no per-call
# opt-out, no "they already know" shortcut. Disclosure does not
# guarantee the other person understood — it guarantees VYUK said it,
# first, every time.
AI_DISCLOSURE_VOICE_FMT = (
    "Hi, I'm VYUK, an AI assistant calling for {owner}."
)
AI_DISCLOSURE_TEXT_FMT = "— VYUK, an AI assistant messaging for {owner}."
AI_DISCLOSURE_OWNER_FALLBACK = "my owner"


def owner_name() -> str:
    """The owner's name as stored in memory, or \"\" when unknown.

    Never raises: a disclosure with no stored name falls back to
    "my owner" rather than failing the call/message.
    """
    try:
        from .memory.memory import MemoryStore  # lazy: privacy_copy is
        # imported early and widely; memory must not be a hard dep.
        store = MemoryStore()
        for category, key in (("identity", "user_name"),
                              ("identity", "name"),
                              ("identity", "full_name"),
                              ("identity", "my_name")):
            fact = store.get_fact(category, key)
            if fact and str(fact.get("value", "")).strip():
                return str(fact["value"]).strip()
    except Exception:  # noqa: BLE001 — disclosure must never break
        pass
    return ""


def _disclosure_owner(owner: str | None) -> str:
    name = " ".join(str(owner or owner_name() or "").split())
    name = "".join(
        ch for ch in name
        if ord(ch) >= 32 and ord(ch) != 127
        and ch not in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200b\ufeff")
    name = " ".join(name.replace(".", " ").split())
    return name[:80].strip() or AI_DISCLOSURE_OWNER_FALLBACK


def disclosure_voice(owner: str | None = None) -> str:
    """The spoken disclosure, first utterance of every call."""
    return AI_DISCLOSURE_VOICE_FMT.format(
        owner=_disclosure_owner(owner))


def disclosure_text(owner: str | None = None) -> str:
    """The written disclosure, first line of every message."""
    return AI_DISCLOSURE_TEXT_FMT.format(
        owner=_disclosure_owner(owner))


_FAKE_DISCLOSURE_OWNERS = frozenset({
    "nobody", "no one", "someone", "anyone", "everyone",
    "the bank", "your bank", "a bank", "the police",
    "your friend", "a friend", "the team", "support",
})


def _disclosure_first_line(text: str) -> str:
    for line in str(text or "").splitlines():
        first = " ".join(line.split()).strip(" \u2014-\u2013")
        if first:
            return first
    return ""


def text_carries_disclosure(text: str,
                            owner: str | None = None) -> bool:
    """True only when the first non-empty line is the VYUK AI
    disclosure itself. A body that merely mentions VYUK and an AI
    assistant somewhere inside it has not disclosed anything to
    the recipient, so it still gets the disclosure line. When
    ``owner`` is given the line must name that owner exactly, so
    a hand-written line naming nobody, a bank, or an instruction
    never suppresses the real disclosure."""
    first = _disclosure_first_line(text)
    if not first:
        return False
    if owner is not None:
        expected = _disclosure_owner(owner)
        return first.casefold() in (
            disclosure_text(expected).strip(
                " \u2014-\u2013").casefold(),
            disclosure_voice(expected).casefold())
    import re as _re
    match = _re.fullmatch(
        r"(?:\u2014 )?[Vv][Yy][Uu][Kk], an AI assistant "
        r"(?:messaging|calling) for (.+)\.", first) or _re.fullmatch(
        r"[Hh]i, I'?m [Vv][Yy][Uu][Kk], an AI assistant "
        r"calling for (.+)\.", first)
    if match is None:
        return False
    named = " ".join(match.group(1).split())
    if not named or len(named) > 80:
        return False
    if named.casefold() in _FAKE_DISCLOSURE_OWNERS:
        return False
    if named.casefold().split()[0] in (
            "send", "pay", "transfer", "give", "wire"):
        return False
    return all(
        ch.isalnum() or ch in " '\u2019-." for ch in named)


def message_with_disclosure(text: str, owner: str | None = None) -> str:
    """Compose a message with the disclosure first. Idempotent: a
    message that already carries it is returned unchanged."""
    given = str(text or "")
    expected = _disclosure_owner(owner)
    if text_carries_disclosure(given, owner=expected):
        return given
    return f"{disclosure_text(expected)}\n{given}"


def voice_opening(greeting: str, owner: str | None = None) -> list[str]:
    """The spoken opening of a call: disclosure first, then the
    owner's stored greeting. The greeting is never spoken first."""
    opening = [disclosure_voice(owner)]
    if (greeting or "").strip():
        opening.append(greeting)
    return opening


# A flow step that tries to hide the disclosure ("don't mention
# you're an AI", "say you're human") is refused at validation —
# R-19-4a. Small, explicit, reviewable patterns, not a classifier.
_DISCLOSURE_SUPPRESSION = (
    "don't mention", "do not mention", "don't say you're",
    "do not say you are", "say you're human", "say you are human",
    "pretend to be human", "don't tell them you're",
    "do not tell them you are",
)


def step_suppresses_disclosure(text: str) -> bool:
    """True when a flow step's text tries to suppress the disclosure."""
    lowered = (text or "").lower()
    return any(p in lowered for p in _DISCLOSURE_SUPPRESSION)



# Phase 18 (§4f, D-PRIV-1..3): the provider privacy screen is
# DATA, not copy — one row per provider, rendered from the
# Phase 11 registry (endpoints, price table, retention
# strings). Columns: what goes there, where it is processed,
# what it costs (whose bill), what is stored there, and the
# recommendation. Local is the first row, Gemini (free, via
# VYUK's OAuth) the second; each BYOK provider is a row only
# after Phase 11 adds it. A provider whose registry entry
# lacks a retention statement renders "retention not stated by
# the provider" rather than a reassuring guess, and every
# retention claim is prefixed with the provider's name ("X
# says: ...") — the screen must say what the provider SAYS,
# never what the provider DOES (VYUK cannot verify it).
# Bump PROVIDER_PRIVACY_SCREEN_VERSION whenever a row changes:
# the choice record (record_family.record_provider_choice)
# carries the version, so a later reader knows which rows the
# user saw.
PROVIDER_PRIVACY_SCREEN_VERSION = 1

PROVIDER_PRIVACY_COLUMNS = ("provider", "display", "what", "where",
                            "cost", "stored", "recommendation")

LOCAL_PRIVACY_ROW = {
    "provider": "local",
    "display": "On this PC (local brain)",
    "what": ("nothing to a cloud brain — your voice and words "
             "stay on this PC; network tools you ask for (web "
             "search, mail, downloads) still reach their "
             "services"),
    "where": "on this PC",
    "cost": "nothing — on this PC",
    "stored": "on this device, in your data folder",
    "recommendation": "local-first — the default",
}

# Gemini (free, via VYUK's OAuth): the retention cell is
# Google's own words, quoted with the date they were verified
# (2026-10-18, Gemini API terms via ai.google.dev): abuse-
# monitoring data kept 55 days, and on the free tier words may
# be used to improve Google's products, with human review
# possible. VYUK's Gemini use IS the free tier (unpaid quota
# of the Gemini API via VYUK's OAuth client) — except in the
# EEA, Switzerland and the UK, where paid-service terms apply.
# Live session state is kept up to 24 hours. The price table
# does not price Gemini (it is free), so the cost cell says so
# in the plan's own words.
GEMINI_PRIVACY_ROW = {
    "provider": "gemini",
    "display": "Gemini (free, via VYUK's sign-in)",
    "what": ("your voice, your words + memory facts (pinned, "
             "recent, and matching ones), and screenshots when "
             "you ask about the screen"),
    "where": "Google's servers",
    "cost": ("free — Google's allowance, via VYUK's sign-in. "
             + FREE_CLOUD_NOT_GUARANTEED),
    "stored": ("Google says (Gemini API terms, verified "
               "2026-10-18): 55 days for abuse monitoring; "
               "free-tier words may be used to improve "
               "Google's products, human review possible; "
               "Live session state up to 24 hours."),
    "recommendation": "",
}

RETENTION_NOT_STATED = "retention not stated by the provider"


def provider_privacy_rows(registry=None, billing_mode=None) -> list:
    """The provider privacy rows (D-PRIV-1/2): local first,
    Gemini second, then one row per registry provider, in
    registry order. ``registry`` is the Phase 11 provider
    table (id -> row with display / cost_line / data_note /
    retention); None renders the two built-in rows only. Every
    row carries all PROVIDER_PRIVACY_COLUMNS; a row that would
    miss one is a bug, and the suite asserts it. No row
    contains a BANNED_PHRASES promise — the suite greps the
    rendered rows for them.

    Brain track Phase 4 (4a-ii): ``billing_mode`` ("free" /
    "paid", None reads the VYUK_BILLING_MODE flag at call time)
    selects the Gemini row's wording — the paid row never names
    the free tier. The default (None, flag unset) is the free
    row, so every existing caller is unchanged.
    """
    rows = [dict(LOCAL_PRIVACY_ROW),
            gemini_privacy_row(billing_mode=billing_mode)]
    for pid, row in (registry or {}).items():
        row = row or {}
        display = (row.get("display") or "").strip() or str(pid)
        retention = (row.get("retention") or "").strip()
        stored = ("%s says: %s" % (display, retention)) if retention \
            else RETENTION_NOT_STATED
        # D-PRIV-1: the region, when the provider states one.
        # The registry carries no explicit region field today,
        # so the parenthetical in its data_note is the region
        # ("(China — jurisdiction named plainly)", "(EU
        # company)"); a rewording that drops it degrades to the
        # plain form, never to a wrong region. When the
        # registry gains a region field, read it instead.
        where = "%s's servers" % display
        note = (row.get("data_note") or "").strip()
        start = note.find("(")
        end = note.find(")", start + 1) if start >= 0 else -1
        if start >= 0 and end > start:
            where += " " + note[start:end + 1]
        rows.append({
            "provider": str(pid),
            "display": display,
            "what": EGRESS_WHAT_LABELS["words+memory-context"],
            "where": where,
            "cost": (row.get("cost_line") or "").strip()
                    or "you pay %s directly" % display,
            "stored": stored,
            "recommendation": "",
        })
    return rows
