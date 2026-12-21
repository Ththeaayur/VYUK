"""Settings redesign (2026-11-16): the voice settings-change
protocol (§5) and the session-grant voice flow (§8/R1).

Core only, stdlib at the top; app_settings / permission_grants /
tool_receipts / live_origin are imported lazily inside the
functions, the codebase's established pattern for core modules
that must never cycle with the funnel.

§5 — one protocol for voice settings changes, no exceptions:
  propose (never silently apply) -> visible confirm (spoken
  "yes" is enough, R2 — the proposal is spoken in plain words
  AND shown on screen; the announcement + one-word/one-tap
  undo is the safety, not a tap gate) -> apply + announce +
  undo (one tap / spoken "undo that", for the next minute) ->
  Activity receipt (what changed, from what to what, how).
  Never from a bare transcript: the change applies to the
  PROPOSED, CONFIRMED change only.
  Blanket GRANTS ("turn everything on") are refused, always.
  "Turn everything OFF" is the one exception — R1 rules deny
  always free by voice, instantly, no confirm — so a deny-all
  revokes every session grant. (§5's "on/off refused, always"
  is overridden for the OFF direction by the later, explicitly
  ruled R1; the ON direction stays refused.)

§8/R1 — session grants (made on screen in Settings), deny
always by voice (his yes). Loophole batch 4 (L-28): voice
grants are REFUSED — a permission grant is an owner act, and
live origin only proves a live session exists, not WHO is
speaking. grant_session_by_voice refuses in words and names
Settings → Permissions; the store-level session grant
(grant_session_only, made on screen) is what the funnel and
the capture guard consult:
  * Standing switches NEVER move by voice (D8 stands). The
    store is never written here — grant_session_only is the
    in-memory layer, and set_permission_state is never called.
  * A session grant widens the fail-closed DEFAULT read — no
    record yet, so mic/camera read "denied" — but never a
    STORED denial (D7/D5: a stored denial is never widened;
    the mic first-use ask is the precedent: "Allow once" opens
    the live mic on a fresh install despite that read). A grant
    is consulted only with live origin (is_live_origin).
  * Every session grant is loud: the GUI strip shows it while
    it lasts with a "keep it on" deep link, and a receipt lands
    in Activity.
  * Deny is always free by voice, instantly, no confirm: it
    clears the session grant. When the standing switch is
    GRANTED, voice cannot flip it (D8) — the deny says so
    plainly and offers the Settings deep link instead of
    pretending the switch moved.
  * The funnel consults a session grant ONLY through
    permission_grants.session_grant_allows (live origin + no
    stored denial), and NEVER for microphone — the mic keeps
    its D2 carve-out: funnel mic tools refuse until Settings
    flips; the mic session grant opens only the live-voice
    stream, as today (audio_devices_mic already consults
    has_session_grant itself).

The funnel handler (core/funnel/tools_handlers_command_url.py)
routes live-origin app_settings calls through here; chat
(non-live) "set" applies directly as it has since v5.52 —
typed, visible, user-initiated — so the existing tool
contract and its tests are untouched.
"""

from __future__ import annotations

import math
import re
import time
import uuid

#: Undo window for a voice-applied change (thinking doc §5).
UNDO_WINDOW_S = 60.0
PROPOSAL_WINDOW_S = 300.0
GUI_ACTION_WINDOW_S = 120.0

#: One pending proposal at a time: a new proposal replaces the
#: old one (the old one is then dead — confirming it answers
#: "there is no change waiting").
_PENDING: dict | None = None

#: The last voice-applied change, for undo:
#: {"key", "label", "old", "new", "expires_at"}.
_LAST_CHANGE: dict | None = None

#: One pending GUI action for the Assistant strip to carry out
#: once ("open_connect" | "open_settings" (+ "card")).
_GUI_ACTION: dict = {}

#: The browser was refused for lack of a session — the funnel's
#: guided no-session refusal just fired (first-run onboarding,
#: 2026-11-16). The Assistant strip reads this and offers
#: "Connect my browser". In-memory only, session-scoped — never
#: persisted, never a permission, never a flip: it only notes
#: that a browser call just refused, so the strip can offer the
#: way back.
_BROWSER_NO_SESSION: bool = False


def note_browser_no_session() -> None:
    """Record that a browser call just refused for lack of a
    session (the strip's way back). Never raises."""
    global _BROWSER_NO_SESSION
    try:
        _BROWSER_NO_SESSION = True
    except Exception:  # noqa: BLE001 — the note never breaks a refusal
        pass


def browser_no_session_active() -> bool:
    """True when the strip should offer the browser connect."""
    try:
        return bool(_BROWSER_NO_SESSION)
    except Exception:  # noqa: BLE001 — fail closed, the strip hides
        return False


def clear_browser_no_session() -> None:
    """Drop the no-session note — a browser call succeeded, or
    the user opened the connect flow. Never raises."""
    global _BROWSER_NO_SESSION
    try:
        _BROWSER_NO_SESSION = False
    except Exception:  # noqa: BLE001
        pass


#: The first-launch browser offer is live this session
#: (rethink Build 5, §9.1): the Home strip shows ONE quiet
#: "Connect my browser — one tap, about a minute" offer on the
#: first launch after the update, dismissible, never repeated.
#: In-memory only, session-scoped: True from the first paint of
#: the offer until it is dismissed or the browser connects. The
#: DURABLE half is the QSettings key
#: ``browser/connect_offer_shown`` (config_spec) — True once the
#: offer has been SHOWN, so a later launch never repeats it even
#: if this launch ended without a dismiss or a connect. The
#: refusal + strip button stays the durable way back.
_BROWSER_OFFER_ACTIVE: bool = False


def browser_offer_shown() -> bool:
    """True once the first-launch offer has been shown (durable
    QSettings flag). Never raises — a broken store reads as not
    shown, so the offer can still appear once."""
    try:
        from .config_spec import qsettings_get as _get

        return bool(_get("browser/connect_offer_shown"))
    except Exception:  # noqa: BLE001 — a broken store reads False
        return False


def note_browser_offer_shown() -> None:
    """Record that the first-launch offer just painted: the
    durable flag (never repeated on a later launch) and the
    session flag (keeps it visible within this launch until
    dismissed or connected). Never raises — a failed persist
    still sets the session flag, so this launch behaves."""
    global _BROWSER_OFFER_ACTIVE
    try:
        _BROWSER_OFFER_ACTIVE = True
    except Exception:  # noqa: BLE001 — the note never breaks a paint
        pass
    try:
        from .config_spec import qsettings_set_noted as _set_noted

        # Round-3 item 14: a failed persist is logged + recorded
        # (feed marker) — without it the offer repeats at the next
        # launch with no trace of why. The note never raises, so
        # the session flag above still stands either way.
        _set_noted("browser/connect_offer_shown", True)
    except Exception:  # noqa: BLE001 — a failed persist keeps memory
        pass


def browser_offer_active() -> bool:
    """True while this launch's offer is still live (shown and
    neither dismissed nor connected)."""
    try:
        return bool(_BROWSER_OFFER_ACTIVE)
    except Exception:  # noqa: BLE001 — fail closed, the strip hides
        return False


def clear_browser_offer() -> None:
    """Drop this launch's offer — dismissed, or the browser
    connected. The durable flag is untouched: the offer never
    repeats on a later launch either way. Never raises."""
    global _BROWSER_OFFER_ACTIVE
    try:
        _BROWSER_OFFER_ACTIVE = False
    except Exception:  # noqa: BLE001
        pass

#: Permission words the voice router recognises, in the order
#: the router tries them (longest first, so "home devices"
#: wins over "devices" — there is no bare "devices" id).
_PERMISSION_WORDS: tuple[tuple[str, str], ...] = (
    ("home_devices", "home devices"),
    ("microphone", "microphone"),
    ("microphone", "mic"),
    ("camera", "camera"),
    ("camera", "webcam"),
    ("screen", "screen"),
    ("files", "files"),
    ("browser", "browser"),
    ("browser", "chrome"),
)

#: Words that name a secret / connection request.
_SECRET_WORDS = (
    "api key", "apikey", "api_key", "gemini key", "groq key",
    "cloud key", "add a key", "add my key", "paste a key",
    "paste my key", "connect to the cloud", "connect to cloud",
    "fix the connection", "fix my connection", "cloud",
    "connect",
)

#: Words that name a destructive request (Settings only, typed).
_DESTRUCTIVE_WORDS = (
    "factory reset", "wipe", "erase everything", "erase all",
    "delete everything", "delete all my data", "delete all",
    "revoke all", "revoke everything", "reset everything",
    "reset all settings",
)

#: Grant-direction words / deny-direction words in a value.
_GRANT_WORDS = ("on", "enable", "enabled", "allow", "grant",
                "granted", "yes", "turn on")
_DENY_WORDS = ("off", "disable", "disabled", "deny", "denied",
               "revoke", "revoked", "no", "turn off")


def _phrase_in(phrase: str, text: str) -> bool:
    return re.search(
        r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])",
        text) is not None


def _any_phrase(phrases, text: str) -> bool:
    return any(_phrase_in(phrase, text) for phrase in phrases)


_NEGATORS = ("don't", "do not", "never", "not", "no",
             "dont", "cannot", "can't", "stop")


def _unnegated_phrase(phrases, text: str) -> bool:
    for phrase in phrases:
        for match in re.finditer(
                r"(?<![a-z0-9])" + re.escape(phrase)
                + r"(?![a-z0-9])", text):
            before = text[:match.start()].rstrip()
            before = re.split(r"[,;]", before)[-1]
            words = before.split()
            window = " ".join(words[-3:])
            if not any(_phrase_in(neg, window)
                       for neg in _NEGATORS):
                return True
    return False


def _clean_echo(text: str, cap: int) -> str:
    cleaned = re.sub(
        "[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff"
        "\u206a-\u206f\u180e]", "", str(text))
    cleaned = "".join(
        ch for ch in cleaned
        if ord(ch) >= 32 and not 127 <= ord(ch) <= 159)
    return " ".join(cleaned.split())[:cap]


# ------------------------------------------------------------------ receipts

def _record(tool: str, args: dict, status: str, summary: str,
            *, dispatched: bool = True) -> None:
    """Best-effort Activity receipt. Never raises, never breaks
    the call it records — a failed receipt is a degraded
    observability flag, not a refusal."""
    try:
        from . import tool_receipts as _tr

        receipt = _tr.try_record_attempt(tool=tool, args=args)
        _tr.try_record_outcome(receipt, status=status,
                               summary=summary, dispatched=dispatched)
    except Exception:  # noqa: BLE001 — receipts never break a call
        pass


# ------------------------------------------------------------------ proposal

def _validate_value(key: str, value: str):
    """Resolve a proposed value to its canonical form, or an
    error string. Mirrors core/app_settings.set_setting's
    validation without applying anything (the same helpers,
    so the two can never disagree about what is valid)."""
    from . import app_settings as _as

    value = (value or "").strip()
    if key in ("earcons", "suggestions", "tts_loudness",
               "voice_auto_switch", "calendar_quiet",
               "briefing_enabled", "show_boot", "private_mode"):
        wanted = _as._parse_bool(value)
        if wanted is None:
            return None, (f"'{_as._shown(value)}' isn't on or off — tell me "
                          "'on' or 'off' to change it.")
        return ("on" if wanted else "off"), None
    if key == "briefing_time":
        # Wave 4b (W-54): "Move my briefing to 8 am" — the
        # canonical form is the _parse_briefing_time spelling
        # ("08:00"), the same string set_setting writes back
        # through _confirm_set, so the proposal, the confirm
        # read-back and the read-back verify can never disagree.
        wanted = _as._parse_briefing_time(value)
        if wanted is None:
            return None, (f"'{_as._shown(value)}' isn't a time I can set the "
                          "briefing to — tell me a time like 8 am "
                          "or 07:30.")
        return wanted, None
    if key in _as.CAP_KEYS:
        # Wave 3c (W-15): a cap value is a dollar amount —
        # digits ("$10") or words ("ten dollars"). The canonical
        # form is the _cap_text spelling ("$10"), the same string
        # set_setting writes back through _confirm_set, so the
        # proposal, the confirm read-back and the read-back
        # verify can never disagree. "no cap" clears it.
        low = value.strip().lower()
        if low in ("no cap", "none", "remove", "remove it",
                   "remove the cap", "clear", "clear it", "unset"):
            return "no cap set", None
        amount = _as.parse_dollars(value)
        if amount is None or amount != amount \
                or not _as.CAP_MIN_USD <= amount \
                <= _as.CAP_MAX_USD:
            return None, (f"'{_as._shown(value)}' isn't a dollar amount "
                          "I can store — tell me a cap "
                          "between $0.01 and $1000000, "
                          "like $10.")
        return _as._cap_text(round(float(amount), 2)), None
    if key == "theme":
        wanted = _as._match_name(_as.migrate_theme_name(value),
                                 _as._themes())
        if wanted is None:
            colour = _as._THEME_COLOUR_WORDS.get(value.lower())
            if colour and colour in _as._themes():
                wanted = colour
        if wanted is None:
            return None, (f"'{_as._shown(value)}' doesn't name one theme "
                          "unambiguously. Choices: "
                          + ", ".join(_as._themes()) + ".")
        return _as.migrate_theme_name(wanted), None
    if key == "orb":
        wanted = _as._match_name(value, _as.ORB_STYLES)
        if wanted is None:
            return None, (f"'{_as._shown(value)}' isn't an orb style I know. "
                          f"Choices: {', '.join(_as.ORB_STYLES)}.")
        return wanted, None
    if key == "live_voice":
        from .config import config as _config

        offered = [str(v) for v in getattr(
            _config, "available_voices", [])]
        wanted = _as._match_name(value, offered)
        if wanted is None:
            return None, (f"'{_as._shown(value)}' isn't one of the Live voices. "
                          f"Choices: {', '.join(offered)}.")
        return wanted, None
    if key == "local_voice":
        roster = _as._kokoro_roster()
        for voice_id, voice_label in roster:
            if value.lower() in (voice_id.lower(),
                                 voice_label.lower()) \
                    or value.lower() == \
                    voice_label.split(" — ")[0].lower():
                return voice_id, None
        if re.fullmatch(r"[a-z]{2}_[a-z]+", value.lower()):
            return value.lower(), None
        return None, (f"'{_as._shown(value)}' isn't a Kokoro voice I know. "
                      f"Choices: "
                      + ", ".join(v for v, _ in roster) + ".")
    if key == "language":
        from .languages import LANGUAGES, language_by_name

        entry = language_by_name(value)
        if entry is None:
            return None, (f"'{_as._shown(value)}' doesn't name one language "
                          "unambiguously. Choices: "
                          + ", ".join(e.label for e in LANGUAGES)
                          + ".")
        return entry.label, None
    if key == "cloud_provider":
        # Wave 2 Track A (Phase 11, 11-6): the canonical value
        # is the provider DISPLAY name (like theme / live_voice),
        # so the proposal reads "Gemini → Claude" and the
        # confirm read-back compares display to display. The
        # key check is the same one set_setting applies — the
        # proposal never forms for a keyless provider, and no
        # key is ever asked for by voice.
        low = value.lower()
        if "cheapest" in low or "cheaper" in low:
            return None, _as._cheapest_provider_refusal()
        matched = _as._match_cloud_provider(value)
        if matched is None:
            return None, (f"'{_as._shown(value)}' isn't a brain I know. "
                          f"Choices: {_as._choices_for(key)}.")
        pid, display = matched
        refusal = _as._cloud_provider_key_refusal(pid)
        if refusal is not None:
            return None, refusal
        return display, None
    return None, f"I don't have a chat-settable setting called '{key}'."


def propose_setting_change(setting: str, value: str):
    """Propose a Class B change WITHOUT applying it.

    Returns (proposal, message). The proposal carries a stable
    id the confirm step takes; the message is the plain-words
    proposal the voice speaks AND the strip shows. A failed
    validation returns (None, the honest refusal) — nothing is
    proposed, nothing is stored.
    """
    global _PENDING

    from . import app_settings as _as

    if setting is not None and not isinstance(setting, str):
        return None, _as._unknown_setting(repr(setting))
    if value is not None and not isinstance(value, str):
        return None, ("That value is not text, so nothing was "
                      "proposed. Tell me the new value in words.")
    raw = (setting or "").strip()
    if not raw:
        return None, ("Change which setting? The ones I can change "
                      "by voice are: "
                      + ", ".join(_as.SETTINGS.keys()) + ".")
    if _as._is_excluded(raw):
        return None, _as._exclusion_refusal(raw)
    key = _as._canonical_key(raw)
    if not key:
        return None, _as._unknown_setting(raw)
    value = (value or "").strip()
    if not value:
        return None, (f"{_as.SETTINGS[key][0]} is "
                      f"{_as._current(key)} right now. Tell me the "
                      f"new value — choices: "
                      f"{_as._choices_for(key)}.")
    wanted, error = _validate_value(key, value)
    if error is not None:
        return None, error
    old = _as._current(key)
    if old == wanted:
        return None, (f"{_as.SETTINGS[key][0]} is already {old} — "
                      "nothing to change.")
    proposal = {
        "id": uuid.uuid4().hex[:12],
        "key": key,
        "label": _as.SETTINGS[key][0],
        "old": old,
        "new": wanted,
        "expires_at": time.monotonic() + PROPOSAL_WINDOW_S,
    }
    _PENDING = proposal
    message = (f"Change {proposal['label']} from {old} to {wanted}? "
               "Say yes to apply it, or no to leave it as it is. "
               f"(Proposal #{proposal['id']} — quote it to confirm.)")
    if key == "cloud_provider":
        # Phase 11 §6b: a switch proposed mid-task applies at
        # the next Connect, never mid-turn — the proposal says so.
        message += (" It applies on your next connect — the "
                    "current brain finishes this turn.")
    # The proposal carries its own spoken message, so the Home
    # strip can show exactly what the voice said (pending_
    # proposal returns the dict, not the return tuple).
    proposal["message"] = message
    return dict(proposal), message


def _live_pending() -> dict | None:
    global _PENDING

    if _PENDING is None:
        return None
    expires = _PENDING.get("expires_at")
    if not isinstance(expires, (int, float)) \
            or isinstance(expires, bool) \
            or not math.isfinite(expires) \
            or expires <= time.monotonic():
        _PENDING = None
        return None
    return _PENDING


def pending_proposal() -> dict | None:
    """The pending proposal, or None. A copy — the store is
    never handed out."""
    pending = _live_pending()
    return dict(pending) if pending is not None else None


def confirm_proposal(proposal_id: str) -> str:
    """Apply the pending proposal. The id must match the live
    proposal — a stale id (a replaced proposal) confirms
    nothing. Returns the announcement (applied + undo offer)
    or an honest failure."""
    global _PENDING, _LAST_CHANGE

    pending = _live_pending()
    if pending is None or not isinstance(proposal_id, str) \
            or proposal_id != pending["id"]:
        return ("There's no change waiting to confirm — tell me "
                "what to change and I'll propose it first.")
    proposal = dict(pending)
    _PENDING = None
    from . import app_settings as _as

    try:
        current = _as._current(proposal["key"])
    except Exception:
        current = proposal["old"]
    if current != proposal["old"]:
        return (f"I didn't apply it — {proposal['label']} is "
                f"{current} now, not {proposal['old']} as when "
                "I proposed it. Tell me the change again and "
                "I'll propose it from the current value.")
    try:
        result = _as.set_setting(proposal["key"], proposal["new"])
    except Exception:
        _PENDING = proposal
        return ("I couldn't apply it — saving the setting "
                "failed, so it may not survive a restart. "
                "The change is still waiting; say yes to retry "
                "or no to leave it.")
    text = str(result or "")
    try:
        landed = _as._current(proposal["key"])
    except Exception:
        landed = None
    if landed != proposal["new"] or "unchanged" in text \
            or "Couldn't" in text or "isn't" in text \
            or "doesn't" in text \
            or "nothing was changed" in text:
        return (f"I couldn't apply it — {text} Nothing was "
                "changed.")
    session_only = "session only" in text \
        or "saving it failed" in text
    _LAST_CHANGE = {
        "key": proposal["key"],
        "label": proposal["label"],
        "old": proposal["old"],
        "new": proposal["new"],
        "expires_at": time.monotonic() + UNDO_WINDOW_S,
    }
    _record("app_settings",
            {"action": "set", "setting": proposal["key"],
             "value": proposal["new"], "via": "voice-confirm"},
            "succeeded",
            f"{proposal['label']}: {proposal['old']} → "
            f"{proposal['new']} (voice, confirmed)")
    if proposal["key"] == "cloud_provider":
        # Phase 11 §6b script: the switch applies at the next
        # Connect, and the on-PC brain is the fallback — say
        # both, not just the new name.
        return (f"Done — {proposal['new']} is the cloud brain "
                "from the next time you connect. The on-PC brain "
                f"is still there if {proposal['new']} fails. Say "
                "'undo that' or tap Undo — you've got a minute.")
    if session_only:
        return (f"{proposal['label']} is now {proposal['new']} "
                "for this session only — saving it failed, so "
                "it reverts on restart. Say 'undo that' or tap "
                "Undo — you've got a minute.")
    return (f"{proposal['label']} is now {proposal['new']}. Say "
            "'undo that' or tap Undo — you've got a minute.")


def deny_proposal(proposal_id: str) -> str:
    """Decline the pending proposal. Nothing is applied, nothing
    is stored — the decline itself gets a receipt so Activity
    can tell a declined proposal from a never-proposed one."""
    global _PENDING

    pending = _live_pending()
    if pending is None or not isinstance(proposal_id, str) \
            or proposal_id != pending["id"]:
        return "There's no change waiting — nothing to decline."
    proposal = pending
    _PENDING = None
    from . import app_settings as _as

    try:
        current = _as._current(proposal["key"])
    except Exception:
        current = proposal["old"]
    _record("app_settings",
            {"action": "set", "setting": proposal["key"],
             "value": proposal["new"], "via": "voice-decline"},
            "cancelled",
            f"{proposal['label']}: proposed "
            f"{proposal['old']} → {proposal['new']} (voice), "
            "declined — nothing changed",
            dispatched=False)
    return (f"Left as it is — {proposal['label']} stays "
            f"{current}.")


def undo_available() -> dict | None:
    """The undoable change, with seconds left, or None when the
    minute has passed (an expired undo reads as no undo, never
    as a stale one)."""
    if _LAST_CHANGE is None:
        return None
    expires = _LAST_CHANGE.get("expires_at")
    if not isinstance(expires, (int, float)) \
            or isinstance(expires, bool) \
            or not math.isfinite(expires):
        return None
    left = expires - time.monotonic()
    if left <= 0:
        return None
    out = dict(_LAST_CHANGE)
    out["seconds_left"] = int(left)
    return out


def undo_last_change() -> str:
    """Restore the last voice-applied change, inside its minute.
    Returns the announcement or an honest nothing-to-undo."""
    global _LAST_CHANGE

    change = undo_available()
    if change is None:
        _LAST_CHANGE = None
        return ("Nothing to undo — either nothing changed by voice "
                "yet, or the minute has passed.")
    from . import app_settings as _as

    try:
        current = _as._current(change["key"])
    except Exception:  # noqa: BLE001
        current = change["new"]
    if current != change["new"]:
        _LAST_CHANGE = None
        return (f"I couldn't undo it — {change['label']} was "
                f"changed again since, to {current}, so undoing "
                "would overwrite the newer value.")
    _LAST_CHANGE = None
    try:
        result = _as.set_setting(change["key"], change["old"])
    except Exception:
        _LAST_CHANGE = change
        return ("I couldn't undo it — saving the setting "
                "failed, so it may not survive a restart.")
    text = str(result or "")
    try:
        landed = _as._current(change["key"])
    except Exception:
        landed = None
    if landed != change["old"] or "unchanged" in text \
            or "Couldn't" in text or "isn't" in text \
            or "doesn't" in text \
            or "nothing was changed" in text:
        _LAST_CHANGE = change
        return (f"I couldn't undo it — {text}")
    session_only = "session only" in text \
        or "saving it failed" in text
    _record("app_settings",
            {"action": "set", "setting": change["key"],
             "value": change["old"], "via": "voice-undo"},
            "succeeded",
            f"{change['label']}: {change['new']} → {change['old']} "
            "(voice undo)")
    if session_only:
        return (f"Undone for this session only — "
                f"{change['label']} is back to "
                f"{change['old']}, but saving it failed, so "
                "it reverts on restart.")
    return (f"Undone — {change['label']} is back to "
            f"{change['old']}.")


# ------------------------------------------------------------------ routing

def permission_named(text: str) -> str | None:
    """The permission id named in text, or None."""
    if not isinstance(text, str):
        return None
    low = text.strip().lower()
    for pid, word in _PERMISSION_WORDS:
        if _phrase_in(word, low):
            return pid
    return None


def _permission_setting_named(text: str) -> str | None:
    if not isinstance(text, str):
        return None
    low = re.sub(r"\s+", " ", text.strip().lower()).strip(" .!?")
    for prefix in ("the ", "my "):
        if low.startswith(prefix):
            low = low[len(prefix):]
            break
    for pid, word in _PERMISSION_WORDS:
        forms = {word, word + " permission",
                 word + " access", "grant " + word,
                 "allow " + word, "revoke " + word,
                 "deny " + word, "disable " + word,
                 "enable " + word, "turn " + word,
                 "turn the " + word, "the " + word}
        if low in forms:
            return pid
    return None


def _direction(value: str) -> str | None:
    """'grant' | 'deny' | None from a value's words."""
    if not isinstance(value, str):
        return None
    low = value.strip().lower().replace("\u2019", "'")
    if _any_phrase(("not off", "don't turn off",
                    "do not turn off", "never off"), low):
        return "grant"
    if _any_phrase(("don't revoke", "do not revoke",
                    "never revoke", "don't deny", "do not deny",
                    "never deny", "don't disable",
                    "do not disable", "never disable",
                    "not revoked", "not denied",
                    "not disabled"), low):
        return None
    if _any_phrase(("don't", "do not", "never", "not"), low) \
            and _any_phrase(
                ("on", "enable", "enabled", "allow", "grant",
                 "turn on"), low):
        return "deny"
    deny = _any_phrase(_DENY_WORDS, low)
    grant = _any_phrase(_GRANT_WORDS, low)
    if deny and grant:
        return None
    if deny:
        return "deny"
    if grant:
        return "grant"
    return None


def route_voice_settings_request(setting: str, value: str) -> dict:
    """Route one structured voice settings request.

    Returns {"kind", ...} — kind is one of:
      "class_b"  — a settable preference: {"proposal", "message"}
                   when a proposal was made, else {"message"}.
      "class_a"  — a permission flip: the grant/deny was carried
                   out, or {"action": "open_settings", "card",
                   "permission", "direction"} when voice may not
                   do it (stored denial, or no direction given).
      "class_c"  — a secret / connection: {"action":
                   "open_connect"} (also queued for the strip).
      "class_d"  — destructive: {"message"} refusal.
      "blanket"  — "turn everything on": {"message"} refusal.
      "always_allow" — a spoken "always allow": {"message"}
                   refusal naming the Always allow screen
                   (Build 4 §4.7, D8 — voice never sets one).
      "unknown"  — nothing recognised: {"message"}.
    Never raises, never applies a Class A/C/D change, never
    writes the durable store.
    """
    if setting is not None and not isinstance(setting, str):
        return {"kind": "unknown",
                "message": ("Tell me what to change in words — "
                            "a setting like the theme or the "
                            "voice, or a permission like the "
                            "camera.")}
    if value is not None and not isinstance(value, str):
        return {"kind": "unknown",
                "message": ("Tell me the new value in words — "
                            "nothing was changed.")}
    raw = (setting or "").strip()
    val = (value or "").strip()
    low = (raw + " " + val).lower()
    from . import app_settings as _as_route

    _known_setting = bool(_as_route._canonical_key(raw))
    raw_low = raw.lower()
    from . import always_allow as _aa

    if not _known_setting and _aa.is_always_allow_utterance(low):
        return {"kind": "always_allow",
                "message": _aa.ALWAYS_ALLOW_VOICE_REFUSAL}
    if not _known_setting and _any_phrase(
            ("don't always", "do not always", "not always",
             "never always", "no always"), low):
        return {"kind": "unknown",
                "message": ("Left as it is - nothing was "
                            "changed.")}
    _blanket_named = (
        _phrase_in("everything", raw_low)
        or raw_low.strip(" .!?") in ("all", "all settings")
        or _phrase_in("all settings", raw_low))
    if not _known_setting and _blanket_named:
        if _any_phrase(("except", "but not", "other than"), low):
            return {"kind": "blanket",
                    "message": ("I can't do everything-but-one "
                                "at once - tell me the one "
                                "thing to change, and I will "
                                "leave the rest as it is.")}
        if _any_phrase(("don't turn off", "do not turn off",
                        "not off", "never off",
                        "don't delete", "never delete",
                        "don't wipe", "never wipe"), low):
            return {"kind": "unknown",
                    "message": ("Left as it is - nothing was "
                                "changed.")}
        if _direction(val) == "deny" \
                or _direction(raw) == "deny":
            return {"kind": "deny_all",
                    "message": revoke_all_session_grants()}
        if _direction(val) == "grant" \
                or _direction(raw) == "grant":
            return {"kind": "blanket",
                    "message": ("I can't turn everything on at "
                                "once - a grant is per thing, "
                                "not per everything. Tell me "
                                "one thing, like turn the "
                                "camera on.")}
        return {"kind": "blanket",
                "message": ("Tell me one thing to change - I "
                            "can't do everything at once, and "
                            "nothing was changed.")}
    if not _known_setting and _any_phrase(
            _DESTRUCTIVE_WORDS, low) \
            and not _unnegated_phrase(_DESTRUCTIVE_WORDS, low):
        return {"kind": "unknown",
                "message": ("Left as it is - nothing was "
                            "changed.")}
    if not _known_setting and _unnegated_phrase(
            _DESTRUCTIVE_WORDS, low):
        return {"kind": "class_d",
                "message": ("That one is Settings only, with a "
                            "typed confirmation - voice can't "
                            "touch it. Open Settings to do it.")}
    _provider_switch = (
        _as_route._canonical_key(raw) == "cloud_provider"
        and (not val
             or _as_route._match_cloud_provider(val) is not None))
    if not _provider_switch and (
            not _known_setting
            or _as_route._canonical_key(raw) == "cloud_provider") \
            and _any_phrase(_SECRET_WORDS, low) \
            and not _unnegated_phrase(_SECRET_WORDS, low):
        return {"kind": "unknown",
                "message": ("Left as it is - nothing was "
                            "changed.")}
    if not _provider_switch and (
            not _known_setting
            or _as_route._canonical_key(raw) == "cloud_provider") \
            and _unnegated_phrase(_SECRET_WORDS, low):
        request_gui_action("open_connect")
        return {"kind": "class_c",
                "action": "open_connect",
                "message": ("I'll open the Connect screen - paste "
                            "the key there. I can't take a key "
                            "by voice; spoken keys leak into "
                            "the room and the transcript.")}
    pid = _permission_setting_named(raw)
    if pid is None and _direction(raw) is not None:
        pid = permission_named(val)
    if pid is not None and not _known_setting:
        direction = _direction(val) or _direction(raw)
        if direction == "grant":
            return {"kind": "class_a",
                    "message": grant_session_by_voice(pid)}
        if direction == "deny":
            return {"kind": "class_a",
                    "message": revoke_session_by_voice(pid)}
        request_gui_action("open_settings", card="Permissions",
                           permission=pid)
        return {"kind": "class_a",
                "action": "open_settings",
                "card": "Permissions",
                "permission": pid,
                "message": ("Voice can't flip that switch - say "
                            "off to revoke it for this session, "
                            "or open Settings, Permissions for "
                            "the permanent switch. Voice can't "
                            "grant it.")}
    if not raw:
        return {"kind": "unknown",
                "message": ("Tell me what to change — a setting "
                            "like the theme or the voice, a "
                            "permission like the camera, or the "
                            "connection.")}
    proposal, message = propose_setting_change(raw, val)
    if proposal is None:
        return {"kind": "class_b", "message": message}
    return {"kind": "class_b", "proposal": proposal,
            "message": message}


# ------------------------------------------------------------------ session grants

def grant_session_by_voice(permission_id: str) -> str:
    """Permission grants by voice are REFUSED (loophole batch 4,
    L-28 — the gate that grants itself).

    The old shape granted a permission "for this session only"
    when called from a live session — but live origin only proves
    a live session exists, not WHO is speaking. Any voice in the
    room could say "grant files" and then read and send. A
    permission grant is an owner act, so it is made on screen
    only (Settings → Permissions), never by voice — joining the
    safety-shaped settings, which were already Settings-page-only
    by design. The refusal names the screen and offers the
    Settings deep link. Revoking by voice stays allowed (it
    removes access — the safe direction, not a grant).
    """
    from . import permission_grants as _pg

    pid = permission_id.strip().lower() \
        if isinstance(permission_id, str) else ""
    if pid not in _pg.PERMISSION_IDS:
        shown = _clean_echo(permission_id, 60)
        return f"There's no permission called '{shown}'."
    request_gui_action("open_settings", card="Permissions",
                       permission=pid)
    return (f"I can't grant {pid} by voice — permission grants "
            "are made on screen only, in Settings → Permissions. "
            "Open Settings to grant it there.")


def revoke_session_by_voice(permission_id: str) -> str:
    """Deny by voice: clear one session grant, instantly, no
    confirm. Always works. When the standing switch is
    GRANTED, voice cannot flip it (D8) — the message says so
    plainly and offers the Settings deep link."""
    from . import permission_grants as _pg

    pid = permission_id.strip().lower() \
        if isinstance(permission_id, str) else ""
    if pid not in _pg.PERMISSION_IDS:
        shown = _clean_echo(permission_id, 60)
        return f"There's no permission called '{shown}'."
    _pg.revoke_session_grant(pid)
    _record("settings_voice",
            {"action": "revoke", "permission": pid, "via": "voice"},
            "succeeded",
            f"{pid} session grant cleared (voice deny)")
    if _pg.get_state(pid) == "granted":
        request_gui_action("open_settings", card="Permissions",
                           permission=pid)
        return (f"{pid} is off for this session — but it's still "
                "on in Settings, and voice can't flip that "
                "switch. Open Settings → Permissions to switch "
                "it off for good.")
    return f"{pid} is off for this session."


def revoke_all_session_grants() -> str:
    """Deny-all by voice ("turn everything off"): clear every
    session grant, instantly, no confirm (R1). Standing
    switches are untouched and the message says which ones
    are still on in Settings, if any."""
    from . import permission_grants as _pg

    held = active_session_grants()
    for pid in held:
        _pg.revoke_session_grant(pid)
    _record("settings_voice",
            {"action": "revoke_all", "via": "voice"},
            "succeeded",
            "All session grants cleared (voice deny-all)")
    still_on = [pid for pid in _pg.PERMISSION_IDS
                if _pg.get_state(pid) == "granted"]
    if held:
        tail = (" The Settings switches are untouched"
                + (" — still on there: " + ", ".join(still_on)
                   if still_on else "") + ".")
    else:
        tail = (" Nothing was granted for this session."
                + (" Still on in Settings: " + ", ".join(still_on)
                   if still_on else "") + ".")
    return "Everything is off for this session." + tail


def active_session_grants() -> list[str]:
    """Permission ids holding a session grant right now, in
    PERMISSION_IDS order. The GUI strip reads this."""
    from . import permission_grants as _pg

    return [pid for pid in _pg.PERMISSION_IDS
            if _pg.has_session_grant(pid)]


def session_only_grants() -> list[str]:
    """Session grants the strip may honestly call session-only,
    in PERMISSION_IDS order: active session grants whose
    durable state is NOT granted. A durable grant (e.g. via
    apply_mic_first_use_choice("always"), which also holds a
    session grant so the live mic can open) is not
    session-only — the Settings switch HAS moved — so the
    strip must not claim it. Read-only: the durable store is
    never written here (D8). The GUI strip reads this."""
    from . import permission_grants as _pg

    return [pid for pid in active_session_grants()
            if _pg.get_state(pid) != "granted"]


# ------------------------------------------------------------------ GUI actions

def pending_gui_action() -> dict | None:
    """The queued GUI action (open_connect / open_settings),
    or None. A copy — the store is never handed out."""
    if not _GUI_ACTION:
        return None
    expires = _GUI_ACTION.get("expires_at")
    if not isinstance(expires, (int, float)) \
            or isinstance(expires, bool) \
            or not math.isfinite(expires) \
            or expires <= time.monotonic():
        _GUI_ACTION.clear()
        return None
    return {key: value for key, value in _GUI_ACTION.items()
            if key != "expires_at"}


def clear_gui_action() -> None:
    """Drop the queued GUI action (the strip calls this after
    carrying it out once)."""
    _GUI_ACTION.clear()


def request_gui_action(action: str, card: str | None = None,
                       permission: str | None = None) -> None:
    """Queue a GUI action (the strip consumes it once)."""
    _GUI_ACTION.clear()
    if action not in ("open_connect", "open_settings"):
        return
    _GUI_ACTION["action"] = action
    if isinstance(card, str) and card.strip():
        _GUI_ACTION["card"] = _clean_echo(card, 80)
    if isinstance(permission, str) and permission.strip():
        _GUI_ACTION["permission"] = _clean_echo(permission, 40)
    _GUI_ACTION["expires_at"] = \
        time.monotonic() + GUI_ACTION_WINDOW_S


def reset_for_tests() -> None:
    """Drop all in-memory protocol state (tests only)."""
    global _PENDING, _LAST_CHANGE

    _PENDING = None
    _LAST_CHANGE = None
    _GUI_ACTION.clear()
    clear_browser_no_session()
    clear_browser_offer()
