from __future__ import annotations  # INTENTIONAL (skills split B21): moved code was written under postponed evaluation.
import datetime
import threading
import uuid
# INTENTIONAL (skills split B21): shared store plumbing lives in daily_helpers; AlarmStore methods resolve these by bare name.
from .daily_helpers import STORE_LOCK as _STORE_LOCK
from .daily_helpers import _load_json, _save_json_atomic

# ===========================================================================
# PF-22 — alarms / timers / reminders
# ===========================================================================

def _aware_instant(value):
    if isinstance(value, datetime.datetime) and value.tzinfo is None:
        return value.astimezone()
    return value


_PRUNE_AFTER_DAYS = 30


def _prune_finished(alarms, now):
    """Drop fired/dismissed alarms older than the retention
    window so the store (read on every tick and every HUD
    refresh) stays bounded. Pending and missed alarms are
    never pruned: a missed alarm reports until dismissed."""
    cutoff = now - datetime.timedelta(days=_PRUNE_AFTER_DAYS)
    kept = []
    for alarm in alarms:
        if alarm.status in ("fired", "dismissed"):
            stamp = alarm.fired_at
            try:
                when = (datetime.datetime.fromisoformat(stamp)
                        if isinstance(stamp, str) else alarm.fire_at)
            except ValueError:
                when = alarm.fire_at
            if _aware_instant(when) < cutoff:
                continue
        kept.append(alarm)
    return kept


class Alarm:
    """One persisted alarm. ``status`` is pending | fired |
    dismissed | missed | snoozed (snoozed alarms re-enter as a
    pending alarm at the new fire time). ``fire_at`` is an aware
    instant: an aware value keeps its instant, a naive value is
    read as local wall time at entry and pinned to that instant,
    so travelling or a timezone change between setting and
    firing never moves the alarm. Legacy stored naive values
    read as local wall time in the current zone."""

    def __init__(self, label, fire_at, message="", kind="alarm", alarm_id=None):
        if not isinstance(fire_at, datetime.datetime):
            raise ValueError("alarm fire_at must be a datetime")
        self.id = str(alarm_id) if alarm_id else uuid.uuid4().hex
        self.label = " ".join(str(label).split())[:200] or "Alarm"
        self.fire_at = _aware_instant(fire_at)
        self.message = str(message or "")[:2000]
        self.kind = str(kind or "alarm")
        self.status = "pending"
        self.fired_at = None
        self.snoozed_from = None

    def to_dict(self) -> dict:
        return {
            "id": self.id, "label": self.label,
            "fire_at": self.fire_at.isoformat(), "message": self.message,
            "kind": self.kind, "status": self.status,
            "fired_at": self.fired_at,
            "snoozed_from": self.snoozed_from,
        }

    @classmethod
    def from_dict(cls, data: dict):
        try:
            fire_at = datetime.datetime.fromisoformat(str(data["fire_at"]))
        except (KeyError, ValueError):
            return None
        alarm = cls(data.get("label", ""), fire_at,
                    data.get("message", ""), data.get("kind", "alarm"),
                    data.get("id"))
        alarm.status = str(data.get("status", "pending"))
        if alarm.status not in ("pending", "fired", "dismissed", "missed"):
            alarm.status = "pending"
        fired_at = data.get("fired_at")
        alarm.fired_at = fired_at if isinstance(fired_at, str) else None
        snoozed_from = data.get("snoozed_from")
        alarm.snoozed_from = (snoozed_from
                              if isinstance(snoozed_from, str) else None)
        return alarm


class AlarmStore:
    """Persisted alarms in the caller's store file.

    Firing is explicit: ``tick(now)`` returns the alarms due at
    or before ``now`` and marks them fired (persisted before
    returning, so a crash after tick cannot re-fire them).
    ``check_missed(now)`` is the start-up pass: pending alarms
    whose time already passed while the assistant was down are
    marked ``missed`` and REPORTED in the return value — never
    silently dropped, never silently fired as if on time.
    """

    def __init__(self, store_path):
        if not store_path:
            raise ValueError("AlarmStore requires a caller-provided store_path")
        self.store_path = str(store_path)
        self._lock = _STORE_LOCK

    def _read_all(self) -> list[Alarm]:
        data = _load_json(self.store_path).get("alarms") or []
        alarms = []
        seen_ids = set()
        for item in data:
            if isinstance(item, dict):
                alarm = Alarm.from_dict(item)
                if alarm is not None and alarm.id not in seen_ids:
                    seen_ids.add(alarm.id)
                    alarms.append(alarm)
        return alarms

    def _write_all(self, alarms) -> None:
        with self._lock:
            data = _load_json(self.store_path)
            data["alarms"] = [a.to_dict() for a in alarms]
            _save_json_atomic(self.store_path, data)

    def _add_impl(self, label, fire_at, message="", kind="alarm") -> Alarm:
        alarm = Alarm(label, fire_at, message, kind)
        alarms = self._read_all()
        alarms.append(alarm)
        self._write_all(alarms)
        return alarm

    def _list_impl(self, status: str | None = None) -> list[Alarm]:
        alarms = self._read_all()
        if status is not None:
            alarms = [a for a in alarms if a.status == status]
        return alarms

    def _get_impl(self, alarm_id) -> Alarm | None:
        for alarm in self._read_all():
            if alarm.id == str(alarm_id):
                return alarm
        return None

    def _tick_impl(self, now: datetime.datetime) -> list[Alarm]:
        """Fire every pending alarm due at/before now. Fired state
        is persisted BEFORE the list is returned."""
        now = _aware_instant(now)
        stored = self._read_all()
        alarms = _prune_finished(stored, now)
        due = [a for a in alarms
               if a.status == "pending" and a.fire_at <= now]
        if due:
            for alarm in due:
                alarm.status = "fired"
                alarm.fired_at = now.isoformat()
        if due or len(alarms) != len(stored):
            self._write_all(alarms)
        return due

    def _check_missed_impl(self, now: datetime.datetime,
                           grace: datetime.timedelta | None = None) -> list[Alarm]:
        """Start-up pass: pending alarms whose fire time is already
        past by more than `grace` are marked ``missed`` and
        returned for reporting. One due within the grace window
        stays pending so the tick right after fires it late
        (disclosed) instead of reporting it missed for being
        seconds old at start-up. Already-missed alarms are
        re-reported until dismissed.
        Callers MUST surface the returned list to the user — the
        missed state is also persisted, so a second start still
        reports it until dismissed."""
        now = _aware_instant(now)
        horizon = now - (grace or datetime.timedelta(0))
        stored = self._read_all()
        alarms = _prune_finished(stored, now)
        missed = [a for a in alarms
                  if (a.status == "missed" and a.fire_at < now)
                  or (a.status == "pending" and a.fire_at < horizon)]
        changed = len(alarms) != len(stored)
        for alarm in missed:
            if alarm.status == "pending":
                alarm.status = "missed"
                changed = True
        if changed:
            self._write_all(alarms)
        return missed

    def _dismiss_impl(self, alarm_id) -> bool:
        """Dismiss a fired or missed alarm. Returns False when unknown."""
        alarms = self._read_all()
        for alarm in alarms:
            if alarm.id == str(alarm_id) and alarm.status in ("fired", "missed"):
                alarm.status = "dismissed"
                self._write_all(alarms)
                return True
        return False

    def _snooze_impl(self, alarm_id, minutes: int = 10,
               now: datetime.datetime | None = None) -> Alarm | None:
        """Snooze an alarm by `minutes`. A fired/missed alarm
        re-enters as pending at now + minutes; a pending alarm
        is pushed later by minutes from its scheduled time
        (never pulled earlier than scheduled). Returns the
        alarm, or None when unknown or dismissed."""
        if isinstance(minutes, bool) or not isinstance(minutes, int) \
                or not 1 <= minutes <= 10080:
            return None
        now = _aware_instant(now or datetime.datetime.now())
        alarms = self._read_all()
        for alarm in alarms:
            if alarm.id != str(alarm_id):
                continue
            if alarm.status in ("fired", "missed"):
                base = now
            elif alarm.status == "pending":
                base = max(alarm.fire_at, now)
            else:
                return None
            alarm.snoozed_from = alarm.fire_at.isoformat()
            alarm.fire_at = base + datetime.timedelta(minutes=minutes)
            alarm.status = "pending"
            alarm.fired_at = None
            self._write_all(alarms)
            return alarm
        return None

    def _cancel_impl(self, alarm_id) -> bool:
        alarms = self._read_all()
        kept = [a for a in alarms if a.id != str(alarm_id)]
        if len(kept) == len(alarms):
            return False
        self._write_all(kept)
        return True



    def add(self, label, fire_at, message="", kind="alarm") -> Alarm:
        with _STORE_LOCK:
            return self._add_impl(label, fire_at, message, kind)

    def list(self, status: str | None = None) -> list[Alarm]:
        with _STORE_LOCK:
            return self._list_impl(status)

    def get(self, alarm_id) -> Alarm | None:
        with _STORE_LOCK:
            return self._get_impl(alarm_id)

    def tick(self, now: datetime.datetime) -> list[Alarm]:
        with _STORE_LOCK:
            return self._tick_impl(now)

    def check_missed(self, now: datetime.datetime,
                     grace: datetime.timedelta | None = None) -> list[Alarm]:
        with _STORE_LOCK:
            return self._check_missed_impl(now, grace)

    def dismiss(self, alarm_id) -> bool:
        with _STORE_LOCK:
            return self._dismiss_impl(alarm_id)

    def snooze(self, alarm_id, minutes: int = 10,
               now: datetime.datetime | None = None) -> Alarm | None:
        with _STORE_LOCK:
            return self._snooze_impl(alarm_id, minutes, now)

    def cancel(self, alarm_id) -> bool:
        with _STORE_LOCK:
            return self._cancel_impl(alarm_id)
