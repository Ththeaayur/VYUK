"""VYUK mini orb — Wave 5 (N-01–N-04): proactive nudge + watching light.

Pure logic, no Qt: everything in this module is importable and
testable without a GUI. The widget (gui/mini_orb.py) owns painting
the amber pulse and the watching ring; the window
(gui/window_memory_presence.py) owns the 1 s refresh, the tap
dispatch and the speech; this module owns the three things that
must never drift between them:

* what counts as a waiting item, and in what order it is heard;
* the dismiss record (``claim_nudge_day`` — one claim per day);
* whether the orb may pulse right now (quiet hours, fullscreen).

SOURCES (plan U-2, NAMED at build — the missed-jobs source is
real, not assumed):

* Briefing — the briefing timer in gui/window_memory_routines.py
  (``presence/briefing_enabled`` + ``presence/briefing_time``,
  default 07:30, core/config_spec.py). Waiting = enabled, not yet
  played today (``presence/briefing_last_date`` / the window's
  in-memory fired date), and the configured time has passed.
  Hearing it plays the real briefing (the window's
  ``_play_briefing``, the digest pipeline) — the orb never
  invents briefing text.
* Reminders due — ``core/scheduled_agents._collect_reminders``
  (the ProactiveScheduler's reminders): due = fire time falls
  today and has passed. Only the label is ever spoken or shown,
  allowlisted first (see below).
* Missed jobs — the daily job engine's PERSISTED missed log:
  ``core/desktop/job_scheduler.get_missed()`` (the
  ``scheduler_missed`` SQLite table in the same file as the jobs,
  capped at 100, newest first — ``_read_missed`` returns
  ``job_id / scheduled_at / recorded_at / kind / reason``) PLUS
  the missed reminders the engine's sibling keeps:
  ``core/scheduler.ProactiveScheduler.get_missed_events()``
  (one-shots dropped as expired-while-down). This is the same
  pair the ``status`` action of the scheduled-agents tool
  surfaces (core/scheduled_agents.py, GAPS-26 S-V6). There is NO
  "Missed" widget in gui/window_pages_activity.py — the grep in
  the plan was right — so the Activity page is not a source and
  is never named as one. The task ledger
  (data/task_ledger.json) is NOT a missed-jobs source either:
  it records interrupted / running tasks, not jobs the engine
  failed to fire. A missed job has no friendly name in the log —
  its label is its ``job_id`` (or ``kind``), never invented.
* The daily-nudge machinery (core/daily_count.py:
  ``render_nudge`` / ``nudge_offer`` / ``fire_nudge`` /
  ``claim_nudge_day``) is the DISMISS record and the
  once-a-day guard, not an item source: its render counts
  reminders + routines + calendar events, which is a different
  (count-only) shape from the orb's per-item list.

PRIVACY (H-04, carried forward): every spoken / shown label
passes through ``core.mini_orb_hud.hud_line`` (sanitise THEN
truncate) — a 2FA code, password, ID number or card group in a
reminder label becomes "•••", never spoken or painted. The
briefing is spoken by the digest pipeline, which never renders
a code as a code.

TAP PRECEDENCE (the Wave 5 rules, implemented in the window's
``_mini_orb_tap`` — stated here once so the widget, the window
and the tests cannot disagree):

1. SPEAKING -> interrupt the speech (Wave 1, T-04/D-ORB-02).
   A second tap within 3 s stops the chain instead. Watching
   and nudge meanings do NOT override an in-flight interruption.
2. A chain running -> stop it (Wave 1, S-01/D-ORB-03). Local,
   works with the brain down.
3. Disconnected -> open the main window + connect prompt
   (Wave 1, T-01). A nudge is never "heard" into a dead session.
4. Idle (not speaking, no chain, connected, not listening, not
   thinking) — in this order:
   a. Watching on -> tap DISARMS watching (N-03, D-ORB-10).
      Never re-arms: there is no orb path that sets watch on.
   b. A nudge was heard within ``NUDGE_DISMISS_WINDOW_S`` ->
      tap DISMISSES it (N-02): the day is claimed
      (``claim_nudge_day`` outcome "dismissed"), the pulse
      clears, nothing re-fires today. The orb flashes
      "Tap again to dismiss" after hearing, so the meaning is
      visible before the tap lands.
   c. A nudge is waiting -> tap HEARS the first item (N-02):
      briefing first, then reminders, then missed jobs.
      Hearing claims nothing — only dismiss does.
   d. HUD has content and is not expanded -> tap expands it
      (Wave 3, D-ORB-07).
   e. Otherwise -> talk (Wave 1, T-01).
5. LISTENING -> end the listen (Wave 1). A nudge never
   overrides ending a listen the user started.

Consequences the owner should know (deliberate, not bugs):
* Dismiss clears ALL waiting items for today (one claim per
  day, D-ORB-09) — hearing the briefing and then dismissing
  also clears the due reminder behind it for the day. The
  reminder's own scheduler is untouched: it may still fire
  through its own path; only the orb's pulse stays cleared.
* Dismiss-by-second-tap exists ONLY in the narrow case (4b):
  idle, connected, heard within the window. In every other
  state the Wave 1 meaning wins. Right-click -> Dismiss is the
  always-available, unambiguous dismiss path.
* A tap while watching is on AND VYUK is speaking interrupts
  the speech (rule 1), it does not disarm: tap again once the
  speech stops and the tap disarms (rule 4a).

QUIET + FULLSCREEN (N-04, D-ORB-11):

* Quiet hours — the REAL setting, ``core/w7_wiring_daily.
  notify_allowed`` over the PF-20 QuietHours store
  (``data/daily_v562.json`` "quiet_hours" key, fixed window,
  calendar-aware). While it refuses, the orb does not pulse
  and does not speak a nudge; the items wait (held, not
  dropped — the pulse resumes when quiet hours end). The orb
  never claims the day for quiet: only a dismiss claims.
* Fullscreen — the REAL foreground probe,
  ``core/desktop/vision_capture.foreground_window_rect()``
  (GetForegroundWindow + GetWindowRect on Windows, via the
  routed backend), compared with the primary monitor from
  ``core/desktop/pywinctl_wrapper.monitors()``. Fullscreen =
  the foreground rect covers the primary monitor within
  2 px. Unknown (no foreground rect, no monitors — e.g. this
  Linux cell) reads as NOT fullscreen, never as fullscreen.
  While fullscreen the orb dims to 0.3 and stops pulsing
  (D-ORB-11) — it never hides: a hidden stop button is no
  stop button. The waiting items are kept, so the pulse
  resumes when the fullscreen window goes away.
"""

from __future__ import annotations

import datetime

# D-ORB-09: dismiss = clear for today, recorded via claim_nudge_day.
NUDGE_DISMISSED_OUTCOME = "dismissed"
# N-02: the window in which a tap after hearing a nudge means
# "dismiss" instead of "talk". Long enough to hear a short spoken
# item and decide; short enough that a tap minutes later is
# unambiguously a new talk turn.
NUDGE_DISMISS_WINDOW_S = 60.0
# N-04: the foreground rect must cover the primary monitor this
# tightly to count as fullscreen (borderless games cover it
# exactly; a maximised window with a taskbar gap does not).
_FULLSCREEN_TOLERANCE_PX = 2


def today_iso(now=None) -> str:
    """Today's date ("YYYY-MM-DD") in the nudge timezone
    (Asia/Kolkata, core/daily_count.TIMEZONE) — the same day
    ``fire_nudge`` / ``claim_nudge_day`` use, so the orb's
    dismiss and the engine's claim can never disagree about
    which day it is."""
    try:
        from .daily_count import TIMEZONE as _TZ
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.daily_count import TIMEZONE as _TZ
        except Exception:  # noqa: BLE001 — naive local date
            _TZ = None
    moment = now if now is not None else datetime.datetime.now()
    if _TZ is not None:
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=_TZ)
        else:
            moment = moment.astimezone(_TZ)
    return moment.date().isoformat()


def nudge_claimed_today(store=None, today=None) -> bool:
    """True when the daily-nudge day is already claimed (any
    outcome: spoken, dismissed, missed, quiet, failed) — the
    orb then shows no pulse today. Never raises: an unreadable
    store reads as unclaimed (the pulse may show once more,
    never silently vanish)."""
    try:
        from .daily_count import DailyCountStore as _Store
    except Exception:  # noqa: BLE001
        try:
            from core.daily_count import DailyCountStore as _Store
        except Exception:  # noqa: BLE001 — no store to read
            return False
    try:
        store = store if store is not None else _Store()
        day = today if today is not None else today_iso()
        return store.read().get("last_nudge_date") == day
    except Exception:  # noqa: BLE001 — unreadable is unclaimed
        return False


def dismiss_nudge(store=None, today=None) -> dict:
    """Claim today as dismissed (D-ORB-09). Returns
    ``{"ok", "outcome", "already_claimed"}`` — ok False only
    when the day was already claimed (then nothing is written
    and the caller still clears the pulse: the day is handled
    either way). Never raises."""
    try:
        from .daily_count import DailyCountStore as _Store
    except Exception:  # noqa: BLE001
        try:
            from core.daily_count import DailyCountStore as _Store
        except Exception:  # noqa: BLE001 — no store to claim in
            return {"ok": False, "outcome": "unavailable",
                    "already_claimed": False,
                    "reason": "the daily-count store is unavailable"}
    try:
        store = store if store is not None else _Store()
        day = today if today is not None else today_iso()
        claimed = store.claim_nudge_day(day, NUDGE_DISMISSED_OUTCOME)
        if claimed:
            return {"ok": True, "outcome": NUDGE_DISMISSED_OUTCOME,
                    "already_claimed": False}
        return {"ok": False, "outcome": "already_claimed",
                "already_claimed": True,
                "reason": "today is already claimed"}
    except Exception as exc:  # noqa: BLE001 — a failed claim
        return {"ok": False, "outcome": "failed",
                "already_claimed": False, "reason": str(exc)}


# ---------------------------------------------------------------------------
# Waiting items
# ---------------------------------------------------------------------------

def _parse_fire_at(value):
    """A datetime for a reminder's fire_at (ISO string, naive
    "YYYY-MM-DD HH:MM", or datetime), or None."""
    if isinstance(value, datetime.datetime):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.datetime.fromisoformat(text)
        except ValueError:
            return None
    return None


def _default_reminders():
    """(reminders, error-or-None) from the scheduler — the same
    read the digest and the status action use."""
    try:
        from .scheduled_agents import _collect_reminders as _collect
    except Exception:  # noqa: BLE001
        try:
            from core.scheduled_agents import (
                _collect_reminders as _collect)
        except Exception as exc:  # noqa: BLE001 — no source
            return [], "reminders unreadable: %s" % exc
    try:
        return _collect()
    except Exception as exc:  # noqa: BLE001 — a dead source is zero
        return [], "reminders unreadable: %s" % exc


def _default_missed_jobs():
    """Missed jobs from BOTH engine sources (see module header):
    the job engine's persisted missed log + the scheduler's
    missed-reminder history. Each entry is normalised to
    {"job_id", "label", "kind", "scheduled_at", "reason"}.
    A dead source reads as empty, never as a crash."""
    missed = []
    errors = {}
    try:
        from .desktop import job_scheduler as _engine
    except Exception:  # noqa: BLE001
        try:
            from core.desktop import job_scheduler as _engine
        except Exception as exc:  # noqa: BLE001
            _engine = None
            errors["missed_jobs"] = "job engine unreadable: %s" % exc
    if _engine is not None:
        try:
            result = _engine.get_missed()
            for entry in (result or {}).get("missed") or []:
                if not isinstance(entry, dict):
                    continue
                job_id = str(entry.get("job_id") or
                             entry.get("kind") or "job")
                missed.append({
                    "job_id": job_id,
                    "label": job_id,
                    "kind": str(entry.get("kind") or "job"),
                    "scheduled_at": entry.get("scheduled_at"),
                    "reason": str(entry.get("reason") or ""),
                })
        except Exception as exc:  # noqa: BLE001
            errors["missed_jobs"] = "missed jobs unreadable: %s" % exc
    try:
        from .scheduler import scheduler as _sched
    except Exception:  # noqa: BLE001
        try:
            from core.scheduler import scheduler as _sched
        except Exception as exc:  # noqa: BLE001
            _sched = None
            errors["missed_reminders"] = (
                "reminder scheduler unreadable: %s" % exc)
    if _sched is not None:
        try:
            for entry in _sched.get_missed_events() or []:
                if not isinstance(entry, dict):
                    continue
                label = str(entry.get("label") or
                            entry.get("job_id") or "reminder")
                missed.append({
                    "job_id": label,
                    "label": label,
                    "kind": "reminder",
                    "scheduled_at": entry.get("fire_at"),
                    "reason": str(entry.get("reason") or
                                  "expired while the app was down"),
                })
        except Exception as exc:  # noqa: BLE001
            errors["missed_reminders"] = (
                "missed reminders unreadable: %s" % exc)
    return missed, errors


def collect_waiting(now=None, *, briefing=None, reminders_fn=None,
                    missed_fn=None) -> dict:
    """The waiting items, highest priority first.

    ``briefing`` is None (no briefing source — not waiting) or a
    dict ``{"enabled": bool, "time": "HH:MM",
    "claimed_today": bool}`` — the window reads it from
    QSettings (``presence/briefing_enabled``,
    ``presence/briefing_time``, ``presence/briefing_last_date``
    + its in-memory fired date). ``reminders_fn`` defaults to
    the scheduler read; ``missed_fn`` defaults to the two engine
    missed sources and must return ``(entries, errors)`` like
    ``_default_missed_jobs``.

    Returns ``{"items", "counts", "sources", "errors"}`` where
    each item is ``{"kind", "id", "label", "speak"}`` — ``kind``
    is "briefing" | "reminder" | "missed_job", ``label`` is the
    allowlisted one-liner for the tooltip, ``speak`` is the line
    to say aloud (None for the briefing: the window plays the
    real briefing instead of a fixed line). Order is briefing,
    then reminders (earliest fire first), then missed jobs
    (newest first — the engine already returns them that way).
    A dead source contributes zero items and its error, never a
    crash and never an invented item.
    """
    moment = now if now is not None else datetime.datetime.now()
    today_s = moment.date().isoformat()
    items = []
    errors = {}
    sources = {"briefing": False, "reminders": False,
               "missed_jobs": False}
    # Briefing: enabled, unplayed today, and its time has passed.
    try:
        if isinstance(briefing, dict) and briefing.get("enabled"):
            sources["briefing"] = True
            if not briefing.get("claimed_today"):
                when = str(briefing.get("time") or "07:30")
                try:
                    hh, mm = int(when[:2]), int(when[3:5])
                except (TypeError, ValueError, IndexError):
                    hh, mm = 7, 30
                due_at = moment.replace(hour=hh, minute=mm,
                                        second=0, microsecond=0)
                if moment >= due_at:
                    items.append({
                        "kind": "briefing",
                        "id": "briefing:%s" % today_s,
                        "label": "Your morning briefing is ready.",
                        "speak": None,
                    })
    except Exception:  # noqa: BLE001 — a bad briefing dict is no briefing
        pass
    # Reminders due today, fire time passed, earliest first.
    try:
        if reminders_fn is None:
            reminders, error = _default_reminders()
        else:
            reminders, error = reminders_fn()
        sources["reminders"] = True
        if error:
            errors["reminders"] = error
        due = []
        for r in reminders or []:
            if not isinstance(r, dict):
                continue
            if str(r.get("status") or "").lower() in (
                    "done", "cancelled", "canceled", "fired"):
                continue
            fire_at = _parse_fire_at(r.get("fire_at"))
            if fire_at is None:
                continue
            if fire_at.date().isoformat() != today_s:
                continue
            if fire_at > moment:
                continue
            due.append((fire_at, r))
        due.sort(key=lambda pair: pair[0])
        for _when, r in due:
            label = str(r.get("label") or r.get("message") or
                        "Reminder")
            try:
                from .mini_orb_hud import hud_line as _line
            except Exception:  # noqa: BLE001
                try:
                    from core.mini_orb_hud import hud_line as _line
                except Exception:  # noqa: BLE001 — no allowlist:
                    _line = None
            safe = _line(label) if _line is not None else label
            items.append({
                "kind": "reminder",
                "id": "reminder:%s|%s" % (
                    safe, _when.isoformat(timespec="minutes")),
                "label": "Reminder: %s" % safe,
                "speak": "Reminder: %s." % safe,
            })
    except Exception as exc:  # noqa: BLE001 — a dead source is zero
        errors["reminders"] = str(exc)
    # Missed jobs (engine log + missed reminders), newest first.
    try:
        if missed_fn is None:
            missed, missed_errors = _default_missed_jobs()
        else:
            missed, missed_errors = missed_fn()
        sources["missed_jobs"] = True
        if isinstance(missed_errors, dict):
            errors.update(missed_errors)
        elif missed_errors:
            errors["missed_jobs"] = str(missed_errors)
        for entry in missed or []:
            if not isinstance(entry, dict):
                continue
            label = str(entry.get("label") or entry.get("job_id")
                        or "a job")
            try:
                from .mini_orb_hud import hud_line as _line
            except Exception:  # noqa: BLE001
                try:
                    from core.mini_orb_hud import hud_line as _line
                except Exception:  # noqa: BLE001
                    _line = None
            safe = _line(label) if _line is not None else label
            items.append({
                "kind": "missed_job",
                "id": "missed:%s" % safe,
                "label": "Missed job: %s" % safe,
                "speak": ("A job was missed: %s." % safe),
            })
    except Exception as exc:  # noqa: BLE001 — a dead source is zero
        errors["missed_jobs"] = str(exc)
    counts = {
        "briefing": sum(1 for i in items if i["kind"] == "briefing"),
        "reminders": sum(1 for i in items if i["kind"] == "reminder"),
        "missed_jobs": sum(1 for i in items
                           if i["kind"] == "missed_job"),
    }
    counts["total"] = len(items)
    return {"items": items, "counts": counts, "sources": sources,
            "errors": errors}


# ---------------------------------------------------------------------------
# Quiet hours + fullscreen (N-04)
# ---------------------------------------------------------------------------

def notify_allowed_now(now=None, *, notify_fn=None) -> tuple[bool, str]:
    """(allowed, reason) for a nudge right now, through the real
    quiet-hours gate (``core/w7_wiring_daily.notify_allowed``).
    ``notify_fn`` is the test seam. An unreadable gate reads as
    ALLOWED — a broken quiet store must never silence the user
    (the calendar_quiet_enabled rule). Never raises."""
    try:
        if notify_fn is None:
            try:
                from .w7_wiring_daily import (
                    notify_allowed as _allowed)
            except Exception:  # noqa: BLE001
                from core.w7_wiring_daily import (
                    notify_allowed as _allowed)
            notify_fn = _allowed
        allowed, reason = notify_fn(now)
        return bool(allowed), str(reason or "")
    except Exception:  # noqa: BLE001 — an unreadable gate allows
        return True, ""


def foreground_is_fullscreen(rect_fn=None, screen_fn=None
                             ) -> tuple[bool, str]:
    """(is_fullscreen, reason) for the foreground window right
    now. ``rect_fn`` defaults to
    ``core/desktop/vision_capture.foreground_window_rect()``;
    ``screen_fn`` defaults to the primary monitor from
    ``core/desktop/pywinctl_wrapper.monitors()`` and must return
    ``(left, top, right, bottom)`` or None. Fullscreen = the
    foreground rect covers the primary monitor within
    ``_FULLSCREEN_TOLERANCE_PX``. Unknown (no rect, no monitor)
    is (False, reason) — never a guessed fullscreen. Never
    raises."""
    try:
        if rect_fn is None:
            try:
                from .desktop.vision_capture import (
                    foreground_window_rect as _rect)
            except Exception:  # noqa: BLE001
                from core.desktop.vision_capture import (
                    foreground_window_rect as _rect)
            rect_fn = _rect
        rect = rect_fn()
    except Exception as exc:  # noqa: BLE001 — unreadable is unknown
        return False, "foreground rect unreadable (%s)" % exc
    if rect is None:
        return False, "no foreground window rect"
    try:
        left, top, right, bottom = (int(v) for v in rect)
    except (TypeError, ValueError):
        return False, "foreground rect is not four numbers"
    if right <= left or bottom <= top:
        return False, "foreground rect is empty"
    try:
        if screen_fn is None:
            try:
                from .desktop.pywinctl_wrapper import (
                    monitors as _monitors)
            except Exception:  # noqa: BLE001
                from core.desktop.pywinctl_wrapper import (
                    monitors as _monitors)
            listed = _monitors()
            screen = None
            if isinstance(listed, dict) and listed.get("ok"):
                for mon in listed.get("monitors") or []:
                    if isinstance(mon, dict) and mon.get("primary"):
                        screen = (int(mon["left"]), int(mon["top"]),
                                  int(mon["left"]) + int(mon["width"]),
                                  int(mon["top"]) + int(mon["height"]))
                        break
                if screen is None and listed.get("monitors"):
                    mon = listed["monitors"][0]
                    screen = (int(mon["left"]), int(mon["top"]),
                              int(mon["left"]) + int(mon["width"]),
                              int(mon["top"]) + int(mon["height"]))
            if screen is None:
                return False, ("no monitor geometry — fullscreen "
                               "cannot be judged")
        else:
            screen = screen_fn()
    except Exception as exc:  # noqa: BLE001 — unreadable is unknown
        return False, "monitor geometry unreadable (%s)" % exc
    if screen is None:
        return False, "no monitor geometry"
    try:
        sleft, stop, sright, sbottom = (int(v) for v in screen)
    except (TypeError, ValueError):
        return False, "monitor geometry is not four numbers"
    tol = _FULLSCREEN_TOLERANCE_PX
    covered = (left <= sleft + tol and top <= stop + tol
               and right >= sright - tol and bottom >= sbottom - tol)
    if covered:
        return True, "foreground covers the primary monitor"
    return False, "foreground does not cover the primary monitor"


def may_pulse(waiting: dict, now=None, *, notify_fn=None,
              rect_fn=None, screen_fn=None) -> dict:
    """The pulse decision for one refresh: ``{"pulse": bool,
    "fullscreen": bool, "quiet": bool, "reason": str}``.

    ``waiting`` is a ``collect_waiting`` result. Pulse only when
    items wait AND quiet hours allow AND the foreground is not
    fullscreen. Fullscreen still reports ``fullscreen: True``
    (the window dims the orb); quiet reports ``quiet: True``
    (the items wait, held, not dropped). Never raises."""
    try:
        items = (waiting or {}).get("items") or []
        if not items:
            return {"pulse": False, "fullscreen": False,
                    "quiet": False, "reason": "nothing is waiting"}
        allowed, quiet_reason = notify_allowed_now(
            now, notify_fn=notify_fn)
        if not allowed:
            return {"pulse": False, "fullscreen": False,
                    "quiet": True,
                    "reason": quiet_reason or "quiet hours are on"}
        full, full_reason = foreground_is_fullscreen(
            rect_fn=rect_fn, screen_fn=screen_fn)
        if full:
            return {"pulse": False, "fullscreen": True,
                    "quiet": False,
                    "reason": full_reason}
        return {"pulse": True, "fullscreen": False, "quiet": False,
                "reason": "%d waiting" % len(items)}
    except Exception as exc:  # noqa: BLE001 — a failed decision is no pulse
        return {"pulse": False, "fullscreen": False, "quiet": False,
                "reason": "nudge decision failed: %s" % exc}
