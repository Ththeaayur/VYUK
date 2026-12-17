import datetime
import json
import re
# INTENTIONAL: cross-part names imported from the helpers module
# (bare-name rule, §2 P3) — these resolve in the defining
# module's globals, not the facade's.
from .skills_admin_helpers import (
    _MAX_NAME_CHARS,
    _MAX_TEXT_CHARS,
    _add_months,
    _bad_date_line,
    _broken_note,
    _clean,
    _coerce_int,
    _days_words,
    _delete_fact_by_key,
    _load,
    _nonempty,
    _parse_date,
    _save,
    _store,
    email_from_detail,
    person_key,
    phone_from_detail,
    same_phone,
)


# ---------------------------------------------------------------------------
# CONTACT CARD — labelled details kept per person
# ---------------------------------------------------------------------------

_CONTACT_CATEGORY = "contact"


def _load_contacts() -> tuple[list, int]:
    """(entries, broken_count): {person, detail} dicts."""
    entries, broken = _load(_CONTACT_CATEGORY, {
        "person": _nonempty, "detail": _nonempty})
    for entry in entries:
        entry["person"] = str(entry.get("person") or "")
        entry["detail"] = str(entry.get("detail") or "")
    return entries, broken


def list_contacts() -> list[dict]:
    """Every stored person, grouped — NOT a tool.

    Powers the Contacts list view (Stage 0 features batch 1):
    [{"person", "details": [str, ...]}] sorted by person name,
    details sorted. ``contact_card`` saves/shows one person; this
    is the list of all of them. Raises like ``_load_contacts``
    when the store can't be read — callers say so plainly.
    """
    entries, _broken = _load_contacts()
    grouped: dict[str, dict] = {}
    for entry in entries:
        person = (entry.get("person") or "").strip()
        detail = (entry.get("detail") or "").strip()
        if not person or not detail:
            continue
        key = person_key(person)
        if key not in grouped:
            grouped[key] = {"person": person, "details": []}
        if detail not in grouped[key]["details"]:
            grouped[key]["details"].append(detail)
    out = list(grouped.values())
    for person in out:
        person["details"].sort(key=str.lower)
    out.sort(key=lambda p: p["person"].lower())
    return out


# Wave 4a (W-47): the voice read over list_contacts — the funnel
# handler. The spoken message is capped (a long list is paged,
# never read out in full); the JSON carries the whole list, so
# the brain can answer a follow-up ("who else?") from the same
# result. Read-only: one store read, nothing else.
_SPOKEN_CONTACTS_CAP = 20
_JSON_CONTACTS_CAP = 100


def list_contacts_voice() -> str:
    """\"List my contacts\" — every stored person, spoken.

    Returns a JSON string: {"ok", "message", "contacts",
    "total", "truncated"} — the message is the spoken list
    (first 20 people, then "and N more"), the contacts field
    carries at most the first 100 grouped people with the
    true total beside it, so a 10,000-contact store cannot
    flood the brain with the whole list. A failed store read
    is an honest refusal in the message, never an empty list
    passed off as none.
    """
    try:
        people = list_contacts()
    except Exception as e:  # noqa: BLE001 — a failed read is a sentence
        return json.dumps({
            "ok": False,
            "message": f"Couldn't read the contact cards: {e}",
            "contacts": [], "total": 0, "truncated": False})
    if not people:
        return json.dumps({
            "ok": True,
            "message": ("No contacts saved yet — save one with "
                        "contact_card, action 'save', the person and "
                        "a labelled detail like 'phone: +91 …'."),
            "contacts": [], "total": 0, "truncated": False})
    lines = ["%s — %s" % (person["person"],
                          "; ".join(person["details"]))
             for person in people[:_SPOKEN_CONTACTS_CAP]]
    message = ("Your contacts (%d): %s"
               % (len(people), "; ".join(lines)))
    if len(people) > _SPOKEN_CONTACTS_CAP:
        message += (" …and %d more — ask for one person by name "
                    "to hear their details."
                    % (len(people) - _SPOKEN_CONTACTS_CAP))
    return json.dumps({
        "ok": True, "message": message,
        "contacts": people[:_JSON_CONTACTS_CAP],
        "total": len(people),
        "truncated": len(people) > _JSON_CONTACTS_CAP})


def _contact_key(person: str, detail: str) -> str:
    """The save key for one contact detail.

    Tier 7 (M15): the key used to be
    ``person.lower() + " | " + detail.lower()[:80]`` — two
    details sharing their first 80 characters collided and
    the second overwrote the first. The key now hashes the
    full detail (first 16 hex of SHA-256), so distinct details
    always land distinctly. The legacy key is kept by
    delete_contact_detail as a fallback lookup, so contacts
    saved before this change stay deletable.
    """
    import hashlib
    import unicodedata
    folded = unicodedata.normalize("NFC", detail).casefold()
    return (person_key(person) + " | "
            + hashlib.sha256(
                folded.encode("utf-8")).hexdigest()[:16])


def _detail_residual(detail: str) -> str:
    text = re.sub(r"^[^:]{1,30}:", "", str(detail or ""), count=1)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "", text)
    text = re.sub(r"[+\d][\d\s\-().]*\d", "", text)
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def contact_card(action: str, person: str = "",
                 detail: str = "") -> str:
    """Save one labelled detail for a person ('phone: …',
    'email: …', an address, a note), or show everything stored
    for them."""
    action = str(action or "").strip().lower()
    if action not in ("save", "show", "delete"):
        return ("Contact card actions are 'save', 'show' and "
                "'delete' — e.g. contact_card with action "
                "'save', a person and a labelled detail like "
                "'phone: +91 …'.")
    if action == "delete":
        # Tier 7 (M14): the delete surface already exists as
        # delete_contact_detail — the tool action delegates to
        # it instead of duplicating the verified-delete logic.
        return delete_contact_detail(person, detail)
    clean_person = _clean(person)
    if not clean_person:
        return "That needs the person's name."
    if len(clean_person) > _MAX_NAME_CHARS:
        return (f"That name is {len(clean_person)} characters "
                f"— names are capped at {_MAX_NAME_CHARS}.")
    if action == "show":
        try:
            entries, broken = _load_contacts()
        except Exception as e:  # noqa: BLE001
            return f"Couldn't read the contact cards: {e}"
        mine = [e for e in entries
                if person_key(e["person"]) == person_key(clean_person)]
        if not mine:
            base = (f"No contact details stored for "
                    f"'{clean_person}' yet. Save one with "
                    "contact_card, action 'save', the person "
                    "and a labelled detail.")
            if broken:
                base += " " + _broken_note(broken, "contact")
            return base
        mine.sort(key=lambda e: e["detail"].lower())
        lines = [f"Contact details for {mine[0]['person']} "
                 f"({len(mine)}):"]
        for entry in mine:
            lines.append(f"• {entry['detail']}")
        if broken:
            lines.append(_broken_note(broken, "contact"))
        return "\n".join(lines)
    # action == "save"
    clean_detail = _clean(detail)
    if not clean_detail:
        return ("Saving a contact detail needs the detail "
                "itself — label it as you save it, e.g. "
                "'phone: …' or 'email: …'.")
    if len(clean_detail) > _MAX_TEXT_CHARS:
        return (f"That detail is {len(clean_detail)} "
                f"characters — details are capped at "
                f"{_MAX_TEXT_CHARS}.")
    key = _contact_key(clean_person, clean_detail)
    payload = {"person": clean_person, "detail": clean_detail}
    note = ""
    try:
        entries, _broken = _load_contacts()
    except Exception:  # noqa: BLE001
        entries = []
    mine = [e for e in entries
            if person_key(e["person"]) == person_key(clean_person)]
    new_phone = phone_from_detail(clean_detail)
    new_email = email_from_detail(clean_detail)
    for entry in mine:
        if entry["detail"].casefold() == clean_detail.casefold():
            continue
        if new_phone and same_phone(
                new_phone, phone_from_detail(entry["detail"])) \
                and _detail_residual(clean_detail) == \
                _detail_residual(entry["detail"]):
            return (f"Already saved for {entry['person']}: "
                    f"{entry['detail']} — that is the same number "
                    "in a different format, so no duplicate was "
                    "added.")
        existing_email = email_from_detail(entry["detail"])
        if new_email and existing_email and \
                new_email.casefold() == existing_email.casefold() \
                and _detail_residual(clean_detail) == \
                _detail_residual(entry["detail"]):
            return (f"Already saved for {entry['person']}: "
                    f"{entry['detail']} — that is the same email "
                    "address, so no duplicate was added.")
    spellings = {e["person"] for e in mine}
    if spellings and clean_person not in spellings:
        note = (" (matched the existing contact '%s')"
                % sorted(spellings)[0])
    try:
        existed = _save(_CONTACT_CATEGORY, key, payload)
    except Exception as e:  # noqa: BLE001
        return f"Couldn't save the contact detail: {e}"
    return (f"{'Updated' if existed else 'Saved'} for "
            f"{clean_person}: {clean_detail}.{note}")


def delete_contact_detail(person: str = "", detail: str = ""):
    """Delete one stored detail for a person, by exact key (UI
    Phase 3, D-P3-08).

    The save key is ``_contact_key(person, detail)`` — a hash
    of the full detail (Tier 7 M15) — and the delete matches
    that key EXACTLY (P3-04): a prefix match could delete a
    different detail that shares the opening words. The
    lookup is the store's own exact key equality
    (``get_fact``), never a substring scan. A legacy key
    (``person.lower() + " | " + detail.lower()[:80]``) is
    tried as a fallback, so details saved before the hash
    change stay deletable. Success is a plain receipt string;
    every failure is an ``_outcome.failed`` — a plain string
    would be read as success by the receipts while the detail
    was never deleted (the F-F501 pattern the calendar/gmail
    writes follow). The delete is verified by re-read: the
    fact must be gone before the receipt names it.
    """
    from . import tool_outcome as _outcome  # R1b: seam wiring
    clean_person = _clean(person)
    if not clean_person:
        return _outcome.failed(
            "That needs the person's name.", "no person named")
    clean_detail = _clean(detail)
    if not clean_detail:
        return _outcome.failed(
            "That needs the detail itself — which labelled detail "
            "should I delete?", "no detail named")
    key = _contact_key(clean_person, clean_detail)
    try:
        fact = _store().get_fact(_CONTACT_CATEGORY, key)
    except Exception as e:  # noqa: BLE001
        return _outcome.failed(
            f"Couldn't read the contact cards: {e}",
            "contact store read failed")
    if fact is None:
        import hashlib
        older_key = (clean_person.lower() + " | "
                     + hashlib.sha256(
                         clean_detail.lower().encode(
                             "utf-8")).hexdigest()[:16])
        if older_key != key:
            try:
                fact = _store().get_fact(_CONTACT_CATEGORY,
                                         older_key)
            except Exception as e:  # noqa: BLE001
                return _outcome.failed(
                    f"Couldn't read the contact cards: {e}",
                    "contact store read failed")
            if fact is not None:
                key = older_key
    if fact is None:
        # Tier 7 (M15): legacy fallback — details saved before
        # the key became a hash still live under the old
        # truncated key.
        legacy_key = (clean_person.lower() + " | "
                      + clean_detail.lower()[:_MAX_NAME_CHARS])
        try:
            fact = _store().get_fact(_CONTACT_CATEGORY,
                                     legacy_key)
        except Exception as e:  # noqa: BLE001
            return _outcome.failed(
                f"Couldn't read the contact cards: {e}",
                "contact store read failed")
        if fact is not None:
            key = legacy_key
    if fact is None:
        return _outcome.failed(
            f"No detail '{clean_detail}' stored for "
            f"'{clean_person}' — nothing was deleted.",
            "detail not found")
    try:
        deleted = bool(_store().delete_fact(fact["id"]))
    except Exception as e:  # noqa: BLE001
        return _outcome.failed(
            f"Couldn't delete that detail: {e}",
            "contact store write failed")
    if not deleted:
        return _outcome.failed(
            "That detail couldn't be deleted just now — it is "
            "still stored.", "contact delete unverified")
    try:
        still = _store().get_fact(_CONTACT_CATEGORY, key)
    except Exception:  # noqa: BLE001
        still = None
    if still is not None:
        return _outcome.failed(
            "That detail couldn't be deleted just now — it is "
            "still stored.", "contact delete unverified")
    return (f"Deleted for {clean_person}: {clean_detail}.")


# ---------------------------------------------------------------------------
# SERVICE SCHEDULE — recurring upkeep with computed due dates,
# plus MAINTENANCE DUE, the read across the schedule
# ---------------------------------------------------------------------------

_SERVICE_CATEGORY = "service"


def _load_services() -> tuple[list, int]:
    """(entries, broken_count): {item, last_done, every_months,
    next_due} dicts."""
    def date_ok(value) -> bool:
        return _parse_date(value) is not None

    entries, broken = _load(_SERVICE_CATEGORY, {
        "item": _nonempty, "next_due": date_ok})
    for entry in entries:
        entry["item"] = str(entry.get("item") or "")
        entry["last_done"] = str(entry.get("last_done") or "")
        entry["next_due"] = str(
            entry.get("next_due") or "").strip()
        months = entry.get("every_months")
        try:
            if isinstance(months, bool):
                raise ValueError("not a number")
            value = float(months)
            if value != value or value in (float("inf"), float("-inf")):
                raise ValueError("not finite")
            entry["every_months"] = max(0, int(value))
        except (TypeError, ValueError, OverflowError):
            entry["every_months"] = 0
    return entries, broken


def service_schedule(action: str, item: str = "",
                     last_done: str = "", every_months=0) -> str:
    """Record when something was last serviced and how often
    it needs doing (the next due date is computed), or list
    the schedule, soonest due first."""
    action = str(action or "").strip().lower()
    if action not in ("save", "list", "delete"):
        return ("Service schedule actions are 'save', 'list' "
                "and 'delete' — e.g. service_schedule with "
                "action 'save', the item, when it was last "
                "done and how many months between services.")
    if action == "delete":
        # Tier 7 (M14): schedules could only be added or
        # overwritten — never deleted.
        clean_item = _clean(item)
        if not clean_item:
            return "Deleting a schedule needs the item's name."
        ok, err = _delete_fact_by_key(
            _SERVICE_CATEGORY, clean_item.lower(), "schedule")
        if not ok:
            return err
        return (f"Deleted the service schedule for "
                f"'{clean_item}'.")
    if action == "list":
        try:
            entries, broken = _load_services()
        except Exception as e:  # noqa: BLE001
            return f"Couldn't read the service schedule: {e}"
        if not entries:
            base = ("No service schedules stored yet. Add "
                    "one with service_schedule, action "
                    "'save', the item, when it was last done "
                    "and the interval in months.")
            if broken:
                base += " " + _broken_note(broken, "schedule")
            return base
        today = datetime.date.today()
        entries.sort(key=lambda e: e["next_due"])
        lines = [f"Service schedule ({len(entries)}):"]
        for entry in entries[:50]:
            due = _parse_date(entry["next_due"])
            delta = (due - today).days
            if delta < 0:
                status = f"overdue ({_days_words(delta)})"
            elif delta == 0:
                status = "due today"
            else:
                status = f"due {_days_words(delta)}"
            line = (f"• {entry['item']} — next due "
                    f"{entry['next_due']} ({status})")
            details = []
            if entry["last_done"]:
                details.append(
                    f"last done {entry['last_done']}")
            if entry["every_months"]:
                details.append(
                    f"every {entry['every_months']} months")
            if details:
                line += " — " + ", ".join(details)
            lines.append(line)
        if len(entries) > 50:
            lines.append(
                f"...and {len(entries) - 50} more schedules "
                "not shown, soonest due first.")
        if broken:
            lines.append(_broken_note(broken, "schedule"))
        return "\n".join(lines)
    # action == "save"
    clean_item = _clean(item)
    if not clean_item:
        return "Saving a schedule needs the item's name."
    if len(clean_item) > _MAX_NAME_CHARS:
        return (f"That item name is {len(clean_item)} "
                f"characters — names are capped at "
                f"{_MAX_NAME_CHARS}.")
    done_text = str(last_done or "").strip()
    done_day = _parse_date(done_text)
    if done_day is None:
        return _bad_date_line(done_text)
    if done_day > datetime.date.today():
        return (f"Last done ({done_day.isoformat()}) is in the "
                "future, so nothing was saved - check the date.")
    if isinstance(every_months, bool):
        months = 0
    else:
        try:
            raw_months = float(every_months)
        except (TypeError, ValueError):
            raw_months = float("nan")
        months = (int(raw_months)
                  if raw_months == raw_months
                  and raw_months not in (float("inf"), float("-inf"))
                  and raw_months == int(raw_months)
                  else 0)
    if months < 1 or months > 600:
        return ("The interval needs to be a whole number of "
                "months, 1 to 600 — e.g. 6 for twice a year. "
                "Nothing was saved.")
    due_day = _add_months(done_day, months)
    payload = {"item": clean_item,
               "last_done": done_day.isoformat(),
               "every_months": months,
               "next_due": due_day.isoformat()}
    try:
        existed = _save(_SERVICE_CATEGORY, clean_item.lower(),
                        payload)
    except Exception as e:  # noqa: BLE001
        return f"Couldn't save the schedule: {e}"
    return (f"{'Updated' if existed else 'Saved'} the "
            f"schedule for '{clean_item}' — last done "
            f"{done_day.isoformat()}, every {months} months, "
            f"next due {due_day.isoformat()}.")


def maintenance_due() -> str:
    """What's overdue and what's due within 30 days across
    the service schedule, with due dates and by how much."""
    try:
        entries, broken = _load_services()
    except Exception as e:  # noqa: BLE001
        return f"Couldn't read the service schedule: {e}"
    broken_line = ""
    if broken:
        broken_line = " " + _broken_note(broken, "schedule")
    if not entries:
        return ("No service schedules are stored yet — add "
                "one with service_schedule (the item, when it "
                "was last done, and how many months between "
                "services), and I'll watch the due dates."
                + broken_line)
    today = datetime.date.today()
    horizon = today + datetime.timedelta(days=30)
    enriched = [(entry, _parse_date(entry["next_due"]))
                for entry in entries]
    overdue = sorted([p for p in enriched if p[1] < today],
                     key=lambda p: p[1])
    soon = sorted([p for p in enriched
                   if today <= p[1] <= horizon],
                  key=lambda p: p[1])
    if not overdue and not soon:
        nxt_entry, nxt_day = min(enriched, key=lambda p: p[1])
        return (f"Nothing overdue and nothing due in the "
                f"next 30 days — {len(entries)} schedule"
                f"{'s' if len(entries) != 1 else ''} on file; "
                f"the next is '{nxt_entry['item']}' on "
                f"{nxt_day.isoformat()} "
                f"({_days_words((nxt_day - today).days)})."
                + broken_line)
    lines = ["Maintenance due:"]
    shown = 0
    if overdue:
        lines.append(f"Overdue ({len(overdue)}):")
        for entry, due in overdue[:50]:
            shown += 1
            lines.append(
                f"• {entry['item']} — was due "
                f"{due.isoformat()} (overdue by "
                f"{(today - due).days} day"
                f"{'s' if (today - due).days != 1 else ''}); "
                f"last done {entry['last_done']}, every "
                f"{entry['every_months']} months.")
    if soon and shown < 50:
        lines.append(f"Due within 30 days ({len(soon)}):")
        for entry, due in soon[:50 - shown]:
            shown += 1
            delta = (due - today).days
            when = ("due today" if delta == 0 else
                    f"due {_days_words(delta)}")
            lines.append(
                f"• {entry['item']} — {when} "
                f"({due.isoformat()}); last done "
                f"{entry['last_done']}, every "
                f"{entry['every_months']} months.")
    total_due = len(overdue) + len(soon)
    if total_due > shown:
        lines.append(
            f"...and {total_due - shown} more due items "
            "not shown, most overdue first.")
    if broken:
        lines.append(_broken_note(broken, "schedule"))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# EMERGENCY CARD — one consolidated card, stored locally only
# ---------------------------------------------------------------------------

_EMERGENCY_CATEGORY = "emergency"
_EMERGENCY_KEY = "card"
_EMERGENCY_FIELDS = (("name", "Name"),
                     ("blood_group", "Blood group"),
                     ("allergies", "Allergies"),
                     ("emergency_contact", "Emergency contact"),
                     ("note", "Note"))
# Tier 7 (L22): the same 12+ digit ID-number refusal the
# document vault applies — the emergency card is a name-and-
# note card, never a place for a full ID number.
_ID_NUMBER_RE = re.compile(r"\d{12,}")


def emergency_card(action: str, name: str = "",
                   blood_group: str = "", allergies: str = "",
                   emergency_contact: str = "",
                   note: str = "") -> str:
    """Set the one emergency card (name, blood group,
    allergies, emergency contact, note) or show it back
    verbatim."""
    action = str(action or "").strip().lower()
    if action not in ("set", "show"):
        return ("Emergency card actions are 'set' and "
                "'show' — e.g. emergency_card with action "
                "'set', a name, blood group, allergies and an "
                "emergency contact.")
    if action == "show":
        try:
            fact = _store().get_fact(_EMERGENCY_CATEGORY,
                                     _EMERGENCY_KEY)
        except Exception as e:  # noqa: BLE001
            return f"Couldn't read the emergency card: {e}"
        if fact is None:
            return ("Your emergency card isn't set yet. Set "
                    "it with emergency_card, action 'set' — "
                    "name, blood group, allergies, an "
                    "emergency contact and a note.")
        try:
            stored = json.loads(fact.get("value") or "")
            if not isinstance(stored, dict):
                raise ValueError
        except Exception:  # noqa: BLE001
            return "The stored emergency card couldn't be read."
        lines = ["Emergency card:"]
        for field, label in _EMERGENCY_FIELDS:
            value = str(stored.get(field) or "")
            if value:
                lines.append(f"• {label}: {value}")
        if len(lines) == 1:
            return ("Your emergency card is set but every "
                    "field on it is blank.")
        return "\n".join(lines)
    # action == "set"
    payload = {"name": _clean(name),
               "blood_group": _clean(blood_group),
               "allergies": _clean(allergies),
               "emergency_contact": _clean(emergency_contact),
               "note": _clean(note)}
    for field, label in _EMERGENCY_FIELDS:
        cap = (_MAX_NAME_CHARS if field in ("name", "blood_group")
               else _MAX_TEXT_CHARS)
        if len(payload[field]) > cap:
            return (f"The {label.lower()} is "
                    f"{len(payload[field])} characters — it's "
                    f"capped at {cap}. Nothing was saved.")
    if not any(payload.values()):
        return ("There's nothing to put on the card — give "
                "me at least a name, blood group, allergies, "
                "an emergency contact or a note.")
    # Tier 7 (L22): the vault's ID-number refusal, applied to
    # every emergency-card field before anything is stored — a
    # run of 12+ digits reads as a full ID number, and the
    # card keeps names and notes only.
    for field, label in _EMERGENCY_FIELDS:
        if _ID_NUMBER_RE.search(payload[field]):
            return (f"The {label.lower()} contains what looks "
                    "like a full ID number (12 or more digits "
                    "in a row). The emergency card keeps names "
                    "and notes only — please don't store full "
                    "ID numbers here. Nothing was saved.")
    try:
        _save(_EMERGENCY_CATEGORY, _EMERGENCY_KEY, payload)
    except Exception as e:  # noqa: BLE001
        return f"Couldn't save the emergency card: {e}"
    filled = [label for field, label in _EMERGENCY_FIELDS
              if payload[field]]
    return ("Saved your emergency card ("
            + ", ".join(filled)
            + "). It is stored locally in VYUK's memory "
              "on this machine only — it isn't sent or synced "
              "anywhere.")
