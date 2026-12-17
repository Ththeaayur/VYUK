import datetime
import json
import re
import unicodedata


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------


def _coerce_int(value, default: int, lo: int, hi: int) -> int:
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _coerce_float(value):
    """A float, or None when the value isn't numeric."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _coerce_bool(value) -> bool:
    """True for real booleans and the usual spoken spellings."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in (
        "true", "yes", "1", "given", "done")


def _fmt_amount(value: float) -> str:
    """'1,299.5' / '100' — plain number, no currency symbol."""
    text = f"{value:,.2f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _clean(text) -> str:
    """Collapse whitespace in a free-text field."""
    return " ".join(str(text or "").split())


def person_key(name) -> str:
    """The identity key for a contact name: NFC, casefolded,
    whitespace collapsed. Composed and decomposed spellings of
    the same name are one person; for plain ASCII names this
    equals the old lower() key, so stored keys do not move."""
    text = unicodedata.normalize("NFC", str(name or ""))
    return " ".join(text.casefold().split())


_PHONE_LABELS = ("phone", "mobile", "whatsapp", "tel", "cell",
                 "telephone", "number")
_EMAIL_LABELS = ("email", "e-mail", "mail")
_EMAIL_RE = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+")


def detail_value(detail, labels):
    """The value after a recognised 'label:' prefix, or None.
    The label match tolerates case and space before the colon
    ('Phone : +91 ...'), the shapes people actually type."""
    text = str(detail or "").strip()
    match = re.match(r"([A-Za-z][A-Za-z-]*)\s*:\s*(.*)$", text,
                     re.DOTALL)
    if match and match.group(1).casefold() in labels:
        return match.group(2).strip()
    return None


def phone_digits(raw):
    """Digits-only international number, or None. Strips
    separators and a leading '+' or '00' international prefix;
    7-15 digits must remain. A trunk '0' is kept: the country
    is not guessed."""
    if raw is None:
        return None
    text = re.sub(r"[\s\-().]", "", str(raw).strip())
    if text.startswith("+"):
        text = text[1:]
    elif text.startswith("00") and len(text) > 9:
        text = text[2:]
    if not text or not all(ch.isdecimal() for ch in text):
        return None
    text = "".join(str(unicodedata.digit(ch)) for ch in text)
    if not 7 <= len(text) <= 15:
        return None
    return text


def same_phone(one, other) -> bool:
    """True when two digit strings are the same subscriber:
    equal, or one is the other with a country/trunk prefix
    (the shorter, at least 9 digits, is a suffix of the
    longer). '+91 98110 12345', '09811012345' and
    '0091 9811012345' are one number, not three."""
    if not one or not other:
        return False
    if one == other:
        return True
    short, long = sorted((one, other), key=len)
    return len(short) >= 9 and long.endswith(short.lstrip("0")) \
        and len(short.lstrip("0")) >= 9


def phone_from_detail(detail):
    """The phone digits in one contact detail, or None. The
    labelled forms ('phone:', 'mobile:', 'whatsapp:' ...) and
    a bare number-shaped detail count; a trailing note in
    brackets ('+91 ... (home)') does not hide the number."""
    text = str(detail or "").strip()
    if not text:
        return None
    value = detail_value(text, _PHONE_LABELS)
    if value is None:
        if re.match(r"[A-Za-z][A-Za-z-]*\s*:", text):
            return None
        value = text
    digits = phone_digits(value)
    if digits is not None:
        return digits
    if value[:1].isdigit() or value.startswith("+"):
        match = re.match(r"\+?[\d][\d\s\-().]{5,}\d", value)
        if match:
            return phone_digits(match.group(0))
    return None


def email_from_detail(detail):
    """The validated email address in one contact detail, or
    None. A labelled detail whose value is not an address is
    not an email, however it is labelled."""
    value = detail_value(detail, _EMAIL_LABELS)
    if value is None:
        return None
    match = _EMAIL_RE.fullmatch(value.strip().strip("<>"))
    return match.group(0) if match else None


def _parse_date(text):
    """A date from a YYYY-MM-DD string, or None."""
    try:
        return datetime.date.fromisoformat(str(text or "").strip())
    except ValueError:
        return None


def _bad_date_line(text) -> str:
    return (f"I couldn't read that date ('{text}') — use "
            "YYYY-MM-DD, e.g. '2027-03-01'. Nothing was saved.")


def _add_months(day: datetime.date, months: int) -> datetime.date:
    """The date `months` calendar months after `day`, the day
    of month clamped to the target month's length (31 Jan + 1
    month lands on the last day of February, never March)."""
    total = (day.year * 12 + (day.month - 1)) + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    if month == 12:
        first_next = datetime.date(year + 1, 1, 1)
    else:
        first_next = datetime.date(year, month + 1, 1)
    last_day = (first_next - datetime.timedelta(days=1)).day
    return datetime.date(year, month, min(day.day, last_day))


def _days_words(delta_days: int) -> str:
    """'today' / 'in 1 day' / 'in 20 days' / '1 day ago' /
    '20 days ago' for a signed day difference from today."""
    if delta_days == 0:
        return "today"
    if delta_days > 0:
        return (f"in {delta_days} day"
                f"{'s' if delta_days != 1 else ''}")
    ago = -delta_days
    return f"{ago} day{'s' if ago != 1 else ''} ago"


def _broken_note(broken: int, noun: str) -> str:
    """The standing disclosure for unreadable stored records."""
    return (f"({broken} stored {noun}"
            f"{'s' if broken != 1 else ''} couldn't be read "
            "and were skipped.)")


# ---------------------------------------------------------------------------
# The seam — persistence sits behind this one function so tests
# can substitute an in-memory store.
# ---------------------------------------------------------------------------


def _store():
    """The memory store singleton — this pack's only persistence
    seam. Tests substitute a temp MemoryStore by replacing this
    function; handlers never touch the singleton directly."""
    from .memory.memory import memory_store  # Phase 3 M2h: memory.py moved to core/memory/memory.py
    return memory_store


def _facts(category: str) -> list:
    """Every stored fact in one category ({id, key, value, ...})."""
    store = _store()
    by_category = getattr(store, "get_facts_by_category", None)
    if callable(by_category):
        facts = by_category(category)
        if isinstance(facts, list):
            return facts
    return [f for f in store.get_all_facts()
            if f.get("category") == category]


def _record_identifier(field, value) -> bool:
    if not isinstance(value, str):
        return False
    tokens = [token for token in re.split(
        r"[^a-z0-9]+", str(field or "").lower()) if token]
    if not tokens or any(token in {
            "password", "passwd", "passphrase", "token", "secret",
            "credential", "credentials", "pin", "apikey"}
            for token in tokens):
        return False
    if "api" in tokens and "key" in tokens:
        return False
    text = value.strip()
    if tokens[-1] in {"hash", "checksum", "digest", "fingerprint"}:
        return re.fullmatch(
            r"(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{56}|"
            r"[0-9a-fA-F]{64}|[0-9a-fA-F]{96}|[0-9a-fA-F]{128})",
            text) is not None
    if tokens[-1] in {"id", "identifier", "uuid", "guid"}:
        return re.fullmatch(
            r"(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
            r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[0-9a-fA-F]{32}|"
            r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}|"
            r"urn:isbn:[0-9Xx-]{10,17})", text) is not None
    return False


def _payload_leaves(field, value):
    if isinstance(value, dict):
        for nested_field, nested_value in value.items():
            yield from _payload_leaves(nested_field, nested_value)
    elif isinstance(value, (list, tuple)):
        for nested_value in value:
            yield from _payload_leaves(field, nested_value)
    else:
        yield field, value


def _save(category: str, key: str, payload: dict) -> bool:
    """Store one payload; True when a fact already lived under
    that key (an update), False for a new record.

    Tier 7 (E-H5): the landed-verification bool from
    ``MemoryStore.save_fact`` is no longer discarded — a write
    that neither raises nor lands raises RuntimeError here, so
    every handler's existing "Couldn't save …" branch reports
    honestly instead of claiming "Saved/Updated". Tier 7
    (M16): admin categories are not in USER_FACT_CATEGORIES
    (they are app state, not user facts, so they stay out of
    the 100-fact cap), but the credential guard is applied
    here instead — a credential-shaped admin value is refused
    before anything is written, exactly as save_fact refuses
    it for user-fact categories. The guard is run per
    (field, value), NOT over the JSON blob: the blob's
    punctuation inflates tokens (a camera URL serialises as
    '"rtsp://127.0.0.1:44659/stream",' and the quotes+comma
    trip the high-entropy token test) so a whole camera config
    was refused for containing a URL — a false positive that
    bricked camera setup (10b follow-up). Bare values keep
    every real refusal (password/api_key/token fields, a note
    naming a password); a URL is user-supplied config, not an
    accidentally stored secret, so it passes.
    """
    from .memory.memory import looks_like_credential
    if looks_like_credential(key, "") or any(
            looks_like_credential(field, str(value))
            and not _record_identifier(field, value)
            for field, value in _payload_leaves("", payload)):
        raise ValueError(
            "I can't store that — it looks like a password, "
            "token or other secret, and secrets are never "
            "stored as facts. Keep it in your password manager.")
    text = json.dumps(payload)
    existed = _store().get_fact(category, key) is not None
    landed = _store().save_fact(category, key, text)
    if not landed:
        raise RuntimeError(
            "the write did not land in the memory store — "
            "nothing was stored")
    return existed


def _delete_fact_by_key(category: str, key: str,
                        label: str) -> tuple[bool, str]:
    """Delete the fact at (category, key) and verify it is
    gone before saying so — the delete pattern the contact
    card already follows (delete_contact_detail).

    Tier 7 (M14): admin records could only ever be added or
    overwritten — there was no way to delete one. Returns
    (True, "") when the fact is gone (or was never there —
    callers distinguish "not found" themselves before
    calling), else (False, refusal) when the read, the
    delete, or the verifying re-read fails.
    """
    try:
        fact = _store().get_fact(category, key)
    except Exception as e:  # noqa: BLE001
        return False, f"Couldn't read the {label}: {e}"
    if fact is None:
        return False, (f"No {label} stored under that key — "
                       "nothing was deleted.")
    try:
        deleted = bool(_store().delete_fact(fact["id"]))
    except Exception as e:  # noqa: BLE001
        return False, f"Couldn't delete that {label}: {e}"
    if not deleted:
        return False, (f"That {label} couldn't be deleted "
                       "just now — it is still stored.")
    try:
        still = _store().get_fact(category, key)
    except Exception:  # noqa: BLE001
        still = None
    if still is not None:
        return False, (f"That {label} couldn't be deleted "
                       "just now — it is still stored.")
    return True, ""


def _load(category: str, required: tuple) -> tuple[list, int]:
    """(entries, broken_count): payloads parsed from one
    category's facts, each entry carrying its fact key as
    '_key'. A fact counts as broken when its payload won't
    parse or one of the `required` fields fails its check —
    required maps field name to a predicate."""
    entries = []
    broken = 0
    for fact in _facts(category):
        try:
            stored = json.loads(fact.get("value") or "")
            if not isinstance(stored, dict):
                raise ValueError
            for field, ok in required.items():
                if not ok(stored.get(field)):
                    raise ValueError
            stored["_key"] = str(fact.get("key") or "")
            entries.append(stored)
        except Exception:  # noqa: BLE001
            broken += 1
    return entries, broken


def _nonempty(value) -> bool:
    return bool(str(value or "").strip())


_MAX_NAME_CHARS = 80
_MAX_TEXT_CHARS = 200
