"""MainWindow memory mixin: routine due/results, briefing, calendar
heads-up, routines/plans refresh.

Split from gui/window_memory.py (GUI split #12 batch 2, move only).
"""
from .plain_error import plain_error_text
import asyncio
import datetime
import json
import os
import threading
from pathlib import Path
from PySide6.QtWidgets import QLabel
from voice_assistant.core.gui_facade import live_session
from voice_assistant.core.gui_facade import qsettings_get


def _polish_row_labels(row_widget):
    """Polish a freshly built row's labels synchronously.

    R3F1: a row added to a layout is not polished by the event
    loop until the next turn, so its labels read the default
    9pt font until then — a reader measuring font sizes right
    after a refresh sees a fifth size (the scifi_activity Qt
    flake). ensurePolished() applies the stylesheet now, so a
    new row reads its styled sizes the moment it exists.
    QListWidget rows do not need this: setItemWidget shows
    (and polishes) them synchronously.
    """
    for _lbl in row_widget.findChildren(QLabel):
        _lbl.ensurePolished()


def _routine_row_name(row_widget):
    """The routine name on a routine row's face, or None for a
    non-routine widget (e.g. the 'No routines yet' label)."""
    name_lbl = row_widget.findChild(QLabel, "activityRowValue")
    if name_lbl is None:
        return None
    return name_lbl.text() or None


def _routine_editor_is_open(row_widget):
    """True when the row's schedule editor is open — the user
    opened it and has not closed it. Uses the editor's own
    hidden flag, not isHidden()/isVisible(): those also read
    the ancestors, so an open editor would read closed while
    the window is hidden (e.g. a refresh during startup).
    The editor is the row's second child widget, as the
    routine-row tests assume."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QWidget as _QWidget

    children = [c for c in row_widget.children()
                if isinstance(c, _QWidget)]
    if len(children) < 2:
        return False
    editor = children[1]
    return not editor.testAttribute(Qt.WidgetAttribute.WA_WState_Hidden)


class MemoryRoutinesMixin:
    """Part-mixin (GUI split #12): method bodies moved verbatim
    from gui/window_memory.py; behaviour is unchanged.
    """

    def _on_routine_run_now(self, routine):
        """The Routines tab's "Run now" tap (RET-2): the run goes
        through the scheduled_agents run_routine action, not the
        coordinator path — a tap is a dispatch, and the gated steps
        inside still ask at run time through the funnel. Scheduled
        firings keep _on_routine_due (the coordinator path with
        plan approval / verification / pause-resume) — this handler
        is only for the explicit tap."""
        try:
            name = str((routine or {}).get("name", "") or "").strip()
        except Exception:  # noqa: BLE001
            name = ""
        if not name:
            return
        threading.Thread(target=self._run_routine_via_action,
                         args=(name,), daemon=True).start()

    def _run_routine_via_action(self, name: str):
        """Run one routine through the scheduled_agents run_routine
        action (RET-2) — the same OperativeAgent/funnel path a voice
        run takes, so a gated step still asks at run time. The
        report comes back on screen via the routine_result signal."""
        try:
            from voice_assistant.core.gui_facade import (
                scheduled_agents as _sa)
            report = _sa.scheduled_agents(action="run_routine", name=name)
        except Exception as exc:  # noqa: BLE001
            report = {"ok": False, "reason": plain_error_text(exc)}
        self.signals.routine_result.emit(
            self._format_routine_report(name, report))

    @staticmethod
    def _format_routine_report(name: str, report) -> str:
        """The run report as screen text: the speakable summary
        first, then one line per step with its real outcome (done /
        refused / failed / not_run) and the funnel's reason."""
        if not isinstance(report, dict):
            return f"Routine '{name}': {report}"
        lines = [str(report.get("summary") or report.get("reason")
                     or "Routine %r: no report" % name)]
        for index, step in enumerate(report.get("steps") or []):
            if not isinstance(step, dict):
                lines.append("%d. %s" % (index + 1, step))
                continue
            line = "%d. %s — %s" % (index + 1, step.get("tool"),
                                    step.get("outcome"))
            if step.get("reason"):
                line += ": %s" % step["reason"]
            duration = step.get("duration_ms")
            if isinstance(duration, (int, float)):
                line += " (%d ms)" % duration
            lines.append(line)
        return "\n".join(lines)

    def _on_routine_due(self, routine):
        """A scheduled routine fired (scheduler thread → Qt signal).
        Connected: ask the live brain to run it. Otherwise: run it
        headless through planner.run_routine, the same registry path."""
        try:
            name = str((routine or {}).get("name", "") or "").strip()
        except Exception:  # noqa: BLE001
            name = ""
        if not name:
            return
        late_seconds = 0
        try:
            late_seconds = int((routine or {}).get("_late_seconds") or 0)
        except Exception:  # noqa: BLE001
            late_seconds = 0
        late_note = ""
        if late_seconds > 900:
            late_note = (
                f" It is running late - it was due "
                f"{late_seconds // 60} minutes ago, while VYUK was "
                "off or asleep; say so when you report it.")
        if self.worker and self.worker.loop and live_session.is_connected:
            flat_name = " ".join(name.split()).replace(
                "'", "").replace("[", "").replace("]", "")
            injected = (
                "[Notice, not from the user: a scheduled routine "
                f"is due. Run the routine named '{flat_name}' "
                "now - use the run_routine tool." + late_note + "]")
            self._note_self_sent(injected)
            try:
                future = asyncio.run_coroutine_threadsafe(
                    live_session.send_text(injected),
                    self.worker.loop)
            except Exception as exc:  # noqa: BLE001 — loop closed, etc.
                # Voice-control batch (2026-11-16, C5): the send
                # never even started — fall back at once instead
                # of leaving the "asking" line as the last word.
                self._add_system(
                    f"⏰ Routine '{name}' — the live send failed "
                    f". {plain_error_text(exc)} Running it directly instead.")
                threading.Thread(
                    target=self._run_routine_headless, args=(name,),
                    daemon=True).start()
                return
            # Voice-control batch (2026-11-16, C5): the future
            # used to be dropped — a send that failed after the
            # is_connected check (session dropped mid-flight, or
            # send_text silently no-opping while disconnected)
            # left the routine unrun with only the "asking" line
            # on screen and no error anywhere. A failed send now
            # falls back to the headless run and says so; a
            # delivered send needs nothing more (the live turn
            # reports back itself). The residual race — a send
            # that no-ops a blink before a reconnect — is noted,
            # not hidden: the callback judges the session state
            # it can see, which is the state the send ran in
            # except for that blink.
            def _on_routine_sent(done_future, _name=name):
                failed = None
                try:
                    done_future.result()
                except Exception as exc:  # noqa: BLE001
                    failed = plain_error_text(exc)
                if failed is None:
                    try:
                        if not live_session.is_connected:
                            failed = "the live session dropped"
                    except Exception:  # noqa: BLE001
                        failed = "the live session state is unreadable"
                if failed is not None:
                    # The callback runs on the worker loop thread,
                    # so the notice goes through the routine_result
                    # signal (Qt thread-safe) — _add_system builds
                    # widgets and is GUI-thread only. _on_routine_
                    # result renders it and refreshes the rows.
                    self.signals.routine_result.emit(
                        f"⏰ Routine '{name}' — the live send failed "
                        f"({failed}); running it directly instead.")
                    threading.Thread(
                        target=self._run_routine_headless, args=(_name,),
                        daemon=True).start()

            try:
                future.add_done_callback(_on_routine_sent)
            except Exception:  # noqa: BLE001 — a future that cannot
                pass           # take a callback is already done
            self._add_system(
                f"⏰ Routine '{name}' — asking VYUK to run it."
                + (f" (due {late_seconds // 60} minutes ago)"
                   if late_seconds > 900 else ""))
        else:
            threading.Thread(
                target=self._run_routine_headless,
                args=(name, late_seconds), daemon=True
            ).start()

    def _run_routine_headless(self, name: str, late_seconds=0):
        try:
            from voice_assistant.core.gui_facade import run_routine  # Phase 3 B2-remainder: planner moved to core/brain/

            summary = str(run_routine(name) or "")
        except Exception as exc:  # noqa: BLE001
            summary = f"Could not run routine '{name}'. {plain_error_text(exc)}"
        lines = [line for line in summary.splitlines() if line.strip()]
        outcome = lines[-1] if lines else summary
        when = (f"ran late (due {late_seconds // 60} minutes ago)"
                if late_seconds > 900 else "ran on schedule")
        self.signals.routine_result.emit(
            f"⏰ Routine '{name}' {when}: {outcome}")

    def _on_routine_result(self, text: str):
        self._add_system(text)
        self._refresh_routines()
        # v5.49 (programme item 32): a finished headless plan run
        # reports back through this same signal — refresh its rows.
        self._refresh_plans()

    def _check_briefing(self, now=None):
        """Speak-first morning briefing, via fire_morning_briefing
        (W-95).

        The minute timer calls this; the fire function owns the
        guarantees — enabled, the configured minute, once per day
        (claim-then-speak), quiet hours, presence, call
        suppression, and the spam ceiling — and stores the
        briefing for the owner to ask for whenever it withholds
        one. The window supplies only its own seams: the digest
        build (the same run_digest text the Play button speaks,
        with the missed-meetings catch-up line appended when the
        fire hands one over), the speak half
        (_speak_briefing_text), the idle probe, and the window's
        own call read. The connected gate stays here: she never
        connects just for this — a disconnected minute is skipped
        silently, exactly as before. D-A66 (the presence gate
        needs idle-probe True) is unchanged by this move — the
        probe is the same one, now passed in as presence_fn —
        and stays a field-check question.
        """
        try:
            if not live_session.is_connected:
                return  # skip silently — try again next minute/day
            from voice_assistant.core import morning_briefing as _mb
            from voice_assistant.core.gui_facade import (
                scheduled_agents as _agents)

            def _build(catchup=None):
                result = _agents.run_digest(speak=False)
                record = (result.get("digest")
                          if isinstance(result, dict) else None)
                if not (isinstance(result, dict) and result.get("ok")
                        and record):
                    record = _agents.load_last_digest()
                text = str((record or {}).get("text") or "")
                if catchup:
                    catchup = str(catchup).strip()
                    if catchup:
                        text = ((text + "\n" + catchup).strip()
                                if text.strip() else catchup)
                return text

            def _presence():
                try:
                    from voice_assistant.core.gui_facade import (
                        w7_wiring_presence as _wp)
                    return _wp._idle_probe_signal()
                except Exception:  # noqa: BLE001 — a broken probe is "unknown"
                    return None

            result = _mb.fire_morning_briefing(
                now=now, settings=self.settings,
                presence_fn=_presence,
                on_call_fn=lambda: bool(
                    getattr(self, "_in_call", lambda: False)()),
                speak_fn=self._speak_briefing_text,
                briefing_fn=_build)
            if isinstance(result, dict) \
                    and result.get("outcome") == "spoken":
                moment = now or datetime.datetime.now()
                self._briefing_fired_date = moment.date().isoformat()
        except Exception:  # noqa: BLE001
            pass

    # -------------------------------- calendar heads-ups (v2.5)
    def _check_calendar_heads_up(self, now=None):
        """Fifteen minutes before something on the calendar starts,
        mention it — in chat, and out loud (through the watcher
        speech path) while she's connected. Each event is announced
        once, ever: the seen-set persists across restarts in
        data/heads_up_seen.json and is saved before the announce,
        so a crash cannot repeat it. Quiet hours hold the
        heads-up unmarked — it announces when quiet ends inside
        the window instead of speaking through quiet hours.
        `now` is injectable for tests."""
        try:
            if not bool(qsettings_get("watchers/enabled", settings=self.settings)):
                return
            if not bool(qsettings_get("watchers/calendar", settings=self.settings)):
                return
            module = self._google_services()
            if module is None or not self._google_connected():
                return
            now = now or datetime.datetime.now().astimezone()
            try:
                from voice_assistant.core.gui_facade import (
                    w7_wiring_daily as _wd)
                allowed, _reason = _wd.notify_allowed(now)
            except Exception:  # noqa: BLE001 — a dead gate is a closed gate
                return
            if not allowed:
                return
            try:
                events = module.next_events(within_hours=2, limit=10)
            except Exception:  # noqa: BLE001
                return
            seen = self._load_heads_up_seen()
            for event in events or []:
                if not isinstance(event, dict) or event.get("all_day"):
                    continue
                start = event.get("start")
                if not isinstance(start, datetime.datetime):
                    continue
                if start.tzinfo is None:
                    start = start.replace(tzinfo=now.tzinfo)
                minutes = (start - now).total_seconds() / 60.0
                if not 0 < minutes <= 15:
                    continue
                key = f"{event.get('id')}|{start.isoformat()}"
                if key in seen:
                    continue
                seen.add(key)
                self._save_heads_up_seen()
                title = " ".join(
                    str(event.get("title") or "").split())[:120] \
                    or "Event"
                whole = int(round(minutes))
                when = ("in under a minute" if whole < 1 else
                        f"in {whole} "
                        f"{'minute' if whole == 1 else 'minutes'}")
                message = (
                    f"Coming up: {title} at {start.strftime('%H:%M')} — "
                    f"{when}"
                )
                location = " ".join(
                    str(event.get("location") or "").split())[:120]
                if location:
                    message += f" ({location})"
                message += "."
                self._add_system(message)
                self._maybe_speak_watcher_notice("calendar_heads_up", message)
                # N4 (v5.44): an event entering its heads-up
                # window is a material ambient change.
                try:
                    _refresh = getattr(self, "_refresh_ambient_context", None)
                    if _refresh is not None:
                        _refresh("calendar_heads_up")
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass

    def _check_meeting_warnings(self, now=None):
        """Phase 14 (14d): one spoken warning per meeting, 10
        minutes before it starts, only when presence confirms
        someone is there — on the same minute beat as the calendar
        heads-ups. Each warning is spoken through the watcher
        speech path (which itself holds notices during a call)
        and posted in chat; the core function owns the once-only
        record and the missed-meeting catch-up. `now` is
        injectable for tests. Never raises."""
        try:
            from voice_assistant.core.gui_facade import (
                morning_briefing as _mb)

            def _speak(text):
                try:
                    self._add_system(text)
                except Exception:  # noqa: BLE001 — chat is best-effort here
                    pass
                try:
                    self._maybe_speak_watcher_notice("meeting_warning", text)
                except Exception:  # noqa: BLE001 — speech is best-effort here
                    pass
                return {"ok": True, "reason": ""}

            _mb.check_meeting_warnings(now=now, speak_fn=_speak)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _heads_up_seen_path():
        from voice_assistant.core.gui_facade import DATA_DIR

        return Path(DATA_DIR) / "heads_up_seen.json"

    def _load_heads_up_seen(self) -> set:
        """The persisted announced-event keys, loaded once. A missing
        or corrupt file is simply an empty set — heads-ups degrade
        to at-worst repeating themselves, never to crashing."""
        if self._heads_up_seen is None:
            keys = set()
            try:
                with open(self._heads_up_seen_path(), "rb") as handle:
                    blob = handle.read(262145)
                if len(blob) > 262144:
                    raise ValueError("heads-up seen file too large")
                data = json.loads(blob.decode("utf-8"))
                if isinstance(data, list):
                    keys = {k for k in data[:5000]
                            if isinstance(k, str) and len(k) <= 256}
            except Exception:
                keys = set()
            self._heads_up_seen = self._prune_heads_up_seen(keys)
        return self._heads_up_seen

    def _save_heads_up_seen(self):
        if self._heads_up_seen is None:
            return
        try:
            self._heads_up_seen = self._prune_heads_up_seen(self._heads_up_seen)
            path = self._heads_up_seen_path()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(sorted(self._heads_up_seen), indent=1),
                encoding="utf-8")
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _prune_heads_up_seen(keys) -> set:
        """Drop keys whose event started more than two days ago —
        the set stays tiny and current."""
        cutoff = datetime.datetime.now().astimezone() - datetime.timedelta(days=2)
        kept = set()
        for key in list(keys or ())[:5000]:
            if not isinstance(key, str) or len(key) > 256:
                continue
            try:
                start = datetime.datetime.fromisoformat(key.rsplit("|", 1)[-1])
            except ValueError:
                continue
            if start.tzinfo is None:
                start = start.replace(tzinfo=cutoff.tzinfo)
            if start >= cutoff:
                kept.add(key)
        return kept

    def _refresh_routines(self):
        """Rebuild the Reminders page's routine rows from
        planner.get_routines(). No-op until the page has been built."""
        layout = getattr(self, "routines_layout", None)
        if layout is None:
            return
        # R3F1: a row whose schedule editor is OPEN is the user's
        # in-progress edit — a refresh must never delete it (the
        # typed schedule would vanish with the widget). Keep such
        # rows, keyed by routine name, and re-add them in routine
        # order below; rebuild only the rest.
        kept = {}
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is None:
                continue
            name = _routine_row_name(widget)
            if name is not None and _routine_editor_is_open(widget):
                kept[name] = widget
                continue
            # Hide NOW, delete later: a deleteLater-only row
            # keeps painting at its old geometry until the
            # deferred deletion lands, overlapping the row
            # that replaces it — the same stale-label bug
            # _refresh_plans already fixed (the stale "No
            # routines yet" label over the first routine row,
            # caught by the Screen 3 render check).
            widget.hide()
            widget.deleteLater()
        routines = []
        _routines_failed = False
        try:
            from voice_assistant.core.gui_facade import planner  # Phase 3 B2-remainder: planner moved to core/brain/

            getter = getattr(planner, "get_routines", None)
            if getter is not None:
                _raw = getter()
                if not isinstance(_raw, (list, tuple)):
                    raise ValueError("routines did not return a list")
                routines = [r for r in _raw if isinstance(r, dict)]
        except Exception:  # noqa: BLE001
            routines = []
            _routines_failed = True
        if not routines:
            for _widget in kept.values():
                layout.addWidget(_widget)
            if not kept:
                empty = QLabel(
                    "Routines could not be read."
                    if _routines_failed else
                    "No routines yet — ask VYUK: “save a routine…”")
                empty.setObjectName("muted")
                empty.setWordWrap(True)
                layout.addWidget(empty)
            # Phase 1: the Scheduled timeline carries the
            # routines' next runs too — rebuild it whenever the
            # routines change, even when there are none.
            try:
                self._rebuild_scheduled_timeline()
            except Exception:  # noqa: BLE001 — cosmetic
                pass
            return
        live_names = set()
        _routines_total = len(routines)
        for routine in routines[:100]:
            if isinstance(routine, dict):
                name = str(routine.get("name", "") or "Untitled")
                live_names.add(name)
                if name in kept:
                    layout.addWidget(kept[name])
                else:
                    row = self._routine_row(routine)
                    layout.addWidget(row)
                    _polish_row_labels(row)
        if _routines_total > 100:
            _more = QLabel(
                f"{_routines_total - 100} more routine(s) not shown.")
            _more.setObjectName("muted")
            _more.setWordWrap(True)
            layout.addWidget(_more)
        # A kept row whose routine is gone (deleted elsewhere
        # while its editor was open) goes now that nothing
        # references it.
        for _name, _widget in kept.items():
            if _name not in live_names:
                _widget.hide()
                _widget.deleteLater()
        # Phase 1: the Scheduled timeline carries the routines'
        # next runs too — rebuild it whenever the routines
        # change.
        try:
            self._rebuild_scheduled_timeline()
        except Exception:  # noqa: BLE001 — cosmetic
            pass

    # --------------------------------- plans (v5.49, item 32)
    def _refresh_plans(self):
        """Rebuild the Reminders page's Plan rows from
        planner.plan_progress() (v5.49, programme item 32).
        No-op until the page has been built. The plan ids come
        from the public facade seam load_event_plans(); every
        row's numbers come from the public plan_progress()."""
        layout = getattr(self, "plans_layout", None)
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Hide NOW, delete later: a deleteLater-only row
                # keeps painting at its old geometry until the
                # deferred deletion lands, overlapping the row
                # that replaces it (caught by the item-32 render
                # check — the stale "No plans yet" label over the
                # first plan row).
                widget.hide()
                widget.deleteLater()
        self._plan_resume_buttons = {}
        progresses = []
        _plans_failed = False
        _plans_damaged = 0
        try:
            from voice_assistant.core.gui_facade import load_event_plans
            from voice_assistant.core.gui_facade import planner  # Phase 3 B2-remainder: planner moved to core/brain/

            plans, _damaged = load_event_plans()
            _plans_damaged = _damaged if isinstance(
                _damaged, int) and not isinstance(_damaged, bool) else 0
            for plan in plans or []:
                if isinstance(plan, dict) and plan.get("id"):
                    prog = planner.plan_progress(str(plan["id"]))
                    if prog.get("found"):
                        progresses.append(prog)
        except Exception:  # noqa: BLE001 — the page still builds
            progresses = []
            _plans_failed = True
        if _plans_damaged:
            _dmg = QLabel(
                f"{_plans_damaged} damaged plan record(s) "
                "could not be read.")
            _dmg.setObjectName("muted")
            _dmg.setWordWrap(True)
            layout.addWidget(_dmg)
        if not progresses:
            empty = QLabel(
                "Plans could not be read." if _plans_failed else
                "No plans yet — ask VYUK: “make a plan…”")
            empty.setObjectName("muted")
            empty.setWordWrap(True)
            layout.addWidget(empty)
            return
        for prog in progresses:
            row = self._plan_row(prog)
            layout.addWidget(row)
            _polish_row_labels(row)