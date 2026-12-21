"""Presence card, pref toggles, mini-orb, routine-scheduler start.

Split from gui/window_memory.py (GUI split #12 batch 1, move only).
"""

import os
import time
try:
    from voice_assistant.core.gui_facade import config_spec
except Exception:  # noqa: BLE001 — standalone import fallback
    from core.gui_facade import config_spec  # noqa: PLC0415
import threading
from PySide6.QtCore import (
    QMetaObject,
    QThread,
    Qt,
    QTime,
    QTimer,
    Slot,
)
from PySide6.QtWidgets import QApplication
from voice_assistant.core.gui_facade import hotkey_daemon  # Phase 3 D3: moved to core/desktop/
from voice_assistant.core.gui_facade import live_session  # Phase 3 B2h: brain hub moved to core/brain/brain.py
from .plain_error import plain_error_text
from .mini_orb import MiniOrb
from .status_strip import StatusStrip
from voice_assistant.core.gui_facade import qsettings_get, qsettings_set, qsettings_set_noted

#: Wave 1 (D-ORB-02): a tap while SPEAKING interrupts the speech;
#: a second tap within this many seconds stops the chain instead.
_MINI_ORB_INTERRUPT_AGAIN_S = 3.0
#: Wave 1 (D-ORB-14): ms after a stop to check the task really
#: ended — a step that never checks its token is still running.
_MINI_ORB_STOP_VERIFY_MS = 5000
#: Wave 5 (N-02): seconds after hearing a nudge in which an idle
#: tap means "dismiss". The value lives in
#: core/mini_orb_nudge.NUDGE_DISMISS_WINDOW_S; this is the same
#: import pattern as the rest of the file, with the same value as
#: the fallback so a missing module never changes the rule.
try:
    from voice_assistant.core.mini_orb_nudge import (
        NUDGE_DISMISS_WINDOW_S as _MINI_ORB_NUDGE_DISMISS_S)
except Exception:  # noqa: BLE001 — standalone import fallback
    try:
        from core.mini_orb_nudge import (
            NUDGE_DISMISS_WINDOW_S as _MINI_ORB_NUDGE_DISMISS_S)
    except Exception:  # noqa: BLE001 — the rule keeps its value
        _MINI_ORB_NUDGE_DISMISS_S = 60.0


class MemoryPresenceMixin:
    def _init_presence_card(self):
        # States first, connections after: initialising the card must
        # never fire a handler (in particular, never rewrite the
        # Windows autostart entry just because Settings was built).
        state = self._autostart_enabled()
        if state is None:
            self.chk_autostart.setEnabled(False)
            self.presence_status_label.setText("Auto-start is available on Windows.")
        else:
            self.chk_autostart.setChecked(bool(state))
        self.chk_autostart.toggled.connect(self._on_autostart_toggled)
        self.chk_connect_launch.setChecked(
            bool(qsettings_get("presence/connect_on_launch", settings=self.settings)))
        self.chk_connect_launch.toggled.connect(self._on_connect_launch_toggled)
        self.chk_auto_reconnect.setChecked(
            bool(qsettings_get("presence/auto_reconnect", settings=self.settings)))
        self.chk_auto_reconnect.toggled.connect(self._on_auto_reconnect_toggled)
        self.chk_mini_orb.setChecked(
            bool(qsettings_get("presence/mini_orb", settings=self.settings)))
        self.chk_mini_orb.toggled.connect(self._on_mini_orb_pref_toggled)
        self.chk_status_strip.setChecked(
            bool(qsettings_get("presence/status_strip", settings=self.settings)))
        self.chk_status_strip.toggled.connect(self._on_status_strip_pref_toggled)
        self.chk_summon_hotkey.setChecked(
            bool(qsettings_get("presence/summon_hotkey", settings=self.settings)))
        self.chk_summon_hotkey.toggled.connect(self._on_summon_hotkey_pref_toggled)
        self.chk_briefing.setChecked(
            bool(qsettings_get("presence/briefing_enabled", settings=self.settings)))
        self.chk_briefing.toggled.connect(self._on_briefing_pref_toggled)
        saved_time = QTime.fromString(
            str(qsettings_get("presence/briefing_time", settings=self.settings) or "07:30"), "HH:mm")
        self.time_briefing.setTime(saved_time if saved_time.isValid() else QTime(7, 30))
        self.time_briefing.timeChanged.connect(self._on_briefing_time_changed)
        # RET-1: daily nudge opt-in (state lives in
        # data/daily_count.json, not QSettings — the chosen time is
        # a retention preference, not a config field). The toggle is
        # the on-demand opt-in; the time applies from the next day.
        try:
            from voice_assistant.core.gui_facade import daily_count as _dc

            _nudge_state = _dc.DailyCountStore().read()
        except Exception:  # noqa: BLE001 — a dead store reads as opted out
            _nudge_state = {"opted_in": False, "nudge_time": "07:00"}
        self.chk_nudge.setChecked(bool(_nudge_state.get("opted_in")))
        self.chk_nudge.toggled.connect(self._on_nudge_pref_toggled)
        saved_nudge_time = QTime.fromString(
            str(_nudge_state.get("nudge_time") or "07:00"), "HH:mm")
        self.time_nudge.setTime(
            saved_nudge_time if saved_nudge_time.isValid() else QTime(7, 0))
        self.time_nudge.timeChanged.connect(self._on_nudge_time_changed)
        # Watchers pack (v2.3): Notices block — same states-then-
        # connections discipline as the rest of this card.
        self.chk_watch_master.setChecked(
            bool(qsettings_get("watchers/enabled", settings=self.settings)))
        self.chk_watch_master.toggled.connect(self._on_watchers_master_toggled)
        for attr, key in (("chk_watch_battery", "battery"),
                          ("chk_watch_downloads", "downloads"),
                          ("chk_watch_network", "network"),
                          ("chk_watch_welcome", "welcome_back"),
                          ("chk_watch_disk", "disk"),
                          ("chk_watch_calendar", "calendar"),
                          ("chk_watch_clipboard", "clipboard"),
                          ("chk_watch_privacy", "privacy"),
                          ("chk_watch_fullscreen", "fullscreen"),
                          ("chk_watch_load", "load")):
            chk = getattr(self, attr, None)
            if chk is None:
                continue
            chk.setChecked(
                bool(qsettings_get(f"watchers/{key}", settings=self.settings)))
            chk.toggled.connect(
                lambda enabled, k=key: self._on_watcher_kind_toggled(k, enabled))
        # NOSE Wave 3 (v5.45): ambient light defaults OFF (opt-in,
        # N12); foreground awareness defaults on like the other
        # watchers (N13). Separate wiring because their defaults
        # differ from the loop above.
        self.chk_watch_ambient.setChecked(
            bool(qsettings_get("watchers/ambient_light", settings=self.settings)))
        self.chk_watch_ambient.toggled.connect(
            lambda enabled: self._on_watcher_kind_toggled("ambient_light", enabled))
        self.chk_watch_foreground.setChecked(
            bool(qsettings_get("watchers/foreground_app", settings=self.settings)))
        self.chk_watch_foreground.toggled.connect(
            lambda enabled: self._on_watcher_kind_toggled("foreground_app", enabled))
        self._sync_watcher_sub_enabled()

    def _sync_watcher_sub_enabled(self):
        """The per-kind notice checkboxes only mean anything while the
        master 'VYUK notices things' switch is on."""
        master = bool(qsettings_get("watchers/enabled", settings=self.settings))
        for attr in ("chk_watch_battery", "chk_watch_downloads",
                     "chk_watch_network", "chk_watch_welcome",
                     "chk_watch_clipboard", "chk_watch_privacy",
                     "chk_watch_fullscreen", "chk_watch_load",
                     "chk_watch_disk", "chk_watch_calendar",
                     "chk_watch_ambient", "chk_watch_foreground"):
            chk = getattr(self, attr, None)
            if chk is not None:
                chk.setEnabled(master)

    def _on_watchers_master_toggled(self, enabled: bool):
        if not self._settings_toggle_saved(
                "watchers/enabled", enabled,
                getattr(self, "chk_watch_master", None),
                "the notices switch"):
            self._sync_watcher_sub_enabled()
            return
        self._sync_watcher_sub_enabled()
        engine = getattr(self, "_watcher_engine", None)
        engine_failed = False
        if engine is not None:
            try:
                if enabled:
                    engine.start()
                else:
                    engine.stop()
            except Exception as exc:  # noqa: BLE001
                engine_failed = True
                print(f"[Watchers] toggle failed. {plain_error_text(exc)}")
        if engine_failed:
            self._set_presence_status(
                "Notices switch saved, but the watcher itself "
                "couldn't change just now — restart VYUK to "
                "apply it.")
            return
        self._set_presence_status(
            "VYUK will quietly keep an eye on things for you." if enabled
            else "Notices off — VYUK won't watch in the background.")

    def _on_watcher_kind_toggled(self, key: str, enabled: bool):
        widget = None
        for attr in ("chk_watch_battery", "chk_watch_downloads",
                     "chk_watch_network", "chk_watch_welcome",
                     "chk_watch_clipboard", "chk_watch_privacy",
                     "chk_watch_fullscreen", "chk_watch_load",
                     "chk_watch_disk", "chk_watch_calendar",
                     "chk_watch_ambient", "chk_watch_foreground"):
            chk = getattr(self, attr, None)
            if chk is not None and attr[10:] == key.replace(
                    "_back", "").replace("_light", "").replace(
                    "_app", ""):
                widget = chk
                break
        if not self._settings_toggle_saved(
                f"watchers/{key}", enabled, widget,
                f"the {key} notices switch"):
            return
        # UI settings slice: the kind is read live at each
        # watcher event (window_memory.py _on_watcher_event), so
        # the change applies to the next notice — and it had
        # no feedback.
        self._note_settings_feedback(
            f"“{key}” notices on — applies to the next notice."
            if enabled else
            f"“{key}” notices off — applies to the next notice.")

    def _set_presence_status(self, text: str):
        if hasattr(self, "presence_status_label"):
            self.presence_status_label.setText(text)

    # NOTE (Tier 2 Group B): the presence copy of
    # _on_autostart_toggled used to live here — deleted:
    # MainWindow MRO puts the Settings mixin first, so the
    # lifecycle version in window_settings_privacy.py won
    # and this one was dead code. One definition only.

    def _on_connect_launch_toggled(self, enabled: bool):
        if not self._settings_toggle_saved(
                "presence/connect_on_launch", enabled,
                getattr(self, "chk_connect_launch", None),
                "the connect-on-launch switch"):
            return
        self._set_presence_status(
            "VYUK will connect by itself at launch." if enabled
            else "VYUK will wait for you to press Connect.")

    def _on_auto_reconnect_toggled(self, enabled: bool):
        if not self._settings_toggle_saved(
                "presence/auto_reconnect", enabled,
                getattr(self, "chk_auto_reconnect", None),
                "the auto-reconnect switch"):
            return
        if not enabled:
            # Switching it off mid-episode stops the retrying at once.
            self._cancel_reconnect()
        self._set_presence_status(
            "VYUK will quietly reconnect on her own if the connection drops."
            if enabled else
            "Auto-reconnect off — a dropped connection stays dropped.")

    def _on_mini_orb_pref_toggled(self, enabled: bool):
        self._set_mini_orb_visible(bool(enabled))

    def _on_summon_hotkey_pref_toggled(self, enabled: bool):
        if not self._settings_toggle_saved(
                "presence/summon_hotkey", enabled,
                getattr(self, "chk_summon_hotkey", None),
                "the summon hotkey switch"):
            return
        hotkey_daemon.on_summon = (
            (lambda: self.signals.summon_requested.emit()) if enabled else None)
        # UI settings slice: the daemon hook swaps live, but
        # nothing visible said so.
        self._note_settings_feedback(
            "Summon hotkey on — applied." if enabled else
            "Summon hotkey off — applied.")

    def _on_briefing_pref_toggled(self, enabled: bool):
        if not self._settings_toggle_saved(
                "presence/briefing_enabled", enabled,
                getattr(self, "chk_briefing", None),
                "the morning briefing switch"):
            return
        when = self.time_briefing.time().toString("HH:mm")
        self._set_presence_status(
            f"Morning briefing on — {when}, whenever VYUK is connected." if enabled
            else "Morning briefing off.")

    def _on_briefing_time_changed(self, qtime: QTime):
        if not qsettings_set_noted(
                "presence/briefing_time",
                qtime.toString("HH:mm"), settings=self.settings):
            saved = QTime.fromString(
                str(qsettings_get("presence/briefing_time",
                                  settings=self.settings)
                    or "07:30"), "HH:mm")
            edit = getattr(self, "time_briefing", None)
            if edit is not None and saved.isValid():
                edit.blockSignals(True)
                edit.setTime(saved)
                edit.blockSignals(False)
            self._note_settings_feedback(
                "Couldn't save the morning briefing time — "
                "it stays as it was.")
            return
        # UI settings slice: the toggle already reports through
        # the presence status label, but a time change reported
        # nothing — yet _check_briefing reads this time live on
        # every timer tick, so the change applies at the next
        # check.
        self._note_settings_feedback(
            f"Morning briefing time set to "
            f"{qtime.toString('HH:mm')} — plays at that time on "
            "days VYUK is connected.")

    def _on_nudge_pref_toggled(self, enabled: bool):
        """RET-1: one-tap nudge opt-in / opt-out.

        Opt-in schedules the daily job at the chosen time; opt-out
        is durable and cancels the job. A failure is reported in
        the presence status and the checkbox is put back — never
        silent, never a toggle that claims a state it did not reach.
        """
        try:
            from voice_assistant.core.gui_facade import daily_count as _dc

            store = _dc.DailyCountStore()
            if enabled:
                when = self.time_nudge.time().toString("HH:mm")
                _dc.set_opt_in(store, when)
                result = _dc.ensure_nudge_job(store)
                if result.get("ok") or "already set up" in str(
                        result.get("reason", "")):
                    self._set_presence_status(
                        f"Daily nudge on — one spoken nudge at {when}.")
                    return
                raise RuntimeError(result.get("reason", "unknown error"))
            _dc.set_opt_out(store)
            self._set_presence_status(
                "Daily nudge off — it will not ask again.")
        except Exception as exc:  # noqa: BLE001 — report, then put the toggle back
            self._set_presence_status(
                f"Daily nudge change failed. {plain_error_text(exc)}")
            try:
                self.chk_nudge.blockSignals(True)
                self.chk_nudge.setChecked(not enabled)
            finally:
                self.chk_nudge.blockSignals(False)

    def _on_nudge_time_changed(self, qtime: QTime):
        """RET-1: the chosen nudge time lives in the store. While
        opted in, a change re-schedules the job (cancel + ensure);
        while opted out it only updates the stored preference."""
        try:
            from voice_assistant.core.gui_facade import daily_count as _dc

            store = _dc.DailyCountStore()
            when = qtime.toString("HH:mm")
            if not store.read().get("opted_in"):
                store.update(nudge_time=when)
                self._note_settings_feedback(
                    f"Daily nudge time set to {when} — applies when "
                    f"you turn the nudge on.")
                return
            _dc.set_opt_in(store, when)
            try:
                _dc.cancel_nudge_job()
            except Exception:  # noqa: BLE001 — no job yet is fine
                pass
            result = _dc.ensure_nudge_job(store)
            if result.get("ok") or "already set up" in str(
                    result.get("reason", "")):
                self._note_settings_feedback(
                    f"Daily nudge time set to {when}.")
            else:
                raise RuntimeError(result.get("reason", "unknown error"))
        except Exception as exc:  # noqa: BLE001 — report, never silent
            self._set_presence_status(
                f"Daily nudge time change failed. {plain_error_text(exc)}")

    def _sync_mini_orb_presentation(self):
        """Push the current mute / private / reduced-motion state
        to the mini orb (P9, P7 wiring owed): without this the
        two orbs disagree until the next toggle. Never raises."""
        mini = getattr(self, "mini_orb", None)
        if mini is None:
            return
        try:
            from voice_assistant.core.gui_facade import (
                audio_manager as _am)
            mini.set_muted(bool(getattr(_am, "is_muted", False)))
        except Exception:  # noqa: BLE001
            pass
        try:
            from voice_assistant.core.gui_facade import (
                private_mode as _private_mode)
            mini.set_private_mode(bool(_private_mode.private_mode_on()))
        except Exception:  # noqa: BLE001
            pass
        try:
            if hasattr(self, "_motion_reduced"):
                mini.set_reduced_motion(bool(self._motion_reduced()))
        except Exception:  # noqa: BLE001
            pass

    def _forward_to_mini_orb(self, method, value):
        """Call one presentation setter on the mini orb, if it
        exists (P9, P7 wiring owed). Never raises — a missing
        mini orb (or a window built without it) never breaks
        the main-orb path that called here."""
        try:
            mini = getattr(self, "mini_orb", None)
            if mini is None:
                return
            fn = getattr(mini, method, None)
            if callable(fn):
                fn(value)
        except Exception:  # noqa: BLE001 — a mini-orb forward
            pass  # never breaks the main-orb path.

    def _register_orb_degrade_listeners(self):
        """Register the main orb's watchdog listener (P9, P7
        wiring owed, §7 A8): the orb owns the watchdog and the
        window pushes its level everywhere else the ladder
        applies — the mini orb, the Assistant particle field,
        and every HudBackdrop — so one ladder is applied
        everywhere. Backdrops are created lazily, so each
        level change re-discovers them with findChildren
        instead of caching them. The WaveformRibbon has no
        live window instance (only the class in ambience.py),
        so nothing is wired for it. Safe to call again: the
        listener is registered once."""
        vis = getattr(self, "visualizer", None)
        if vis is None or not hasattr(vis, "add_degrade_listener"):
            return
        if getattr(self, "_orb_degrade_listener_registered", False):
            return
        self._orb_degrade_listener_registered = True
        try:
            vis.add_degrade_listener(self._push_orb_degrade_level)
        except Exception:  # noqa: BLE001 — a failed listener
            self._orb_degrade_listener_registered = False  # never
            return  # breaks presence; the orb still degrades alone.
        # Push the current level now, so the first paint already
        # matches the orb instead of waiting for the next change.
        try:
            self._push_orb_degrade_level(int(vis.degrade_level))
        except Exception:  # noqa: BLE001 — a failed first push
            pass  # never breaks presence.

    def _push_orb_degrade_level(self, level):
        """Push one watchdog level to every degrade target but
        the main orb (P9, §7 A8). Never raises."""
        try:
            level = int(level)
        except (TypeError, ValueError):
            return
        mini = getattr(self, "mini_orb", None)
        if mini is not None:
            try:
                mini.set_degrade_level(level)
            except Exception:  # noqa: BLE001
                pass
        field = getattr(self, "particle_field", None)
        if field is not None:
            try:
                field.set_degrade_level(level)
            except Exception:  # noqa: BLE001
                pass
        try:
            from .design_system.backdrop import HudBackdrop
            for bd in self.findChildren(HudBackdrop):
                try:
                    bd.set_degrade_level(level)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001 — a backdrop lookup
            pass  # never breaks a level change.

    def _init_presence(self):
        """Build the mini orb, start the routine scheduler + briefing
        timer, and apply the launch behaviours. Called once, at the
        end of __init__ (settings and the main orb already exist)."""
        try:
            mini = MiniOrb()
            custom = getattr(self.visualizer, "_custom_theme", None)
            if custom:
                mini.set_custom_theme(*custom)
            else:
                mini.set_theme(self.visualizer.theme_name)
            mini.set_orb_style(self.visualizer.orb_style)
            mini.on_click = self._mini_orb_tap
            mini.on_double_click = self._mini_orb_activated
            mini.on_open_main = self._mini_orb_activated
            mini.on_ptt_press = self._mini_orb_ptt_press
            mini.on_ptt_release = self._mini_orb_ptt_release
            # Wave 2 (D-01/P-01): files dropped on the orb, and
            # drag-over-window pointer candidates (+ the menu's
            # confirm/clear rows for the same ask).
            mini.on_drop_files = self._mini_orb_drop_files
            mini.on_pointer_candidate = self._mini_orb_pointer_candidate
            mini.on_pointer_confirm = self._mini_orb_confirm_pointer
            mini.on_pointer_clear = self._mini_orb_clear_pointer
            # Wave 4 (C-01–C-03): context-aware quick actions — the
            # menu is built from the foreground app at open time.
            # chain_running_fn is the window's own truth about a
            # running chain (the Stop row only shows while one
            # runs); the foreground/reflex reads stay the orb's
            # defaults (the real probe, read at open time).
            mini.on_talk = self._mini_orb_menu_talk
            mini.on_stop_chain = self._mini_orb_menu_stop_chain
            mini.on_context_action = self._mini_orb_context_action
            mini.chain_running_fn = self._mini_orb_chain_running
            # Wave 5 (N-02): the menu's "Dismiss nudge" row — the
            # always-available dismiss path (recorded, never silent).
            mini.on_dismiss_nudge = self._mini_orb_dismiss_nudge
            # Wave 2b: the voice sessions route spoken "there" /
            # "click there" / "yes" turns here (core/mini_orb_voice
            # matcher) — one dispatch, never the mixin methods
            # directly, so the GUI-thread hop and the speech
            # capture always apply.
            try:
                from voice_assistant.core.mini_orb_voice import (
                    register_mini_orb_voice_dispatch as _register)
            except Exception:  # noqa: BLE001
                try:
                    from core.mini_orb_voice import (
                        register_mini_orb_voice_dispatch as _register)
                except Exception as exc:  # noqa: BLE001 — voice
                    # routing stays off; the orb still works by tap
                    print(f"[Presence] mini-orb voice routing "
                          f"unavailable: {exc!r}")
                    _register = None
            if _register is not None:
                _register(self._mini_orb_voice_dispatch)
            mini.on_toggle_connect = self._toggle_connection
            mini.on_hide = lambda: self._set_mini_orb_visible(False)
            self.mini_orb = mini
            mini.set_state(self._status_raw or "DISCONNECTED")
        except Exception as exc:
            self.mini_orb = None
            self._report_mini_orb_unavailable(exc)

        # Wave 3 (H-03): the HUD feed — a 1 s GUI-thread timer
        # that reads the three HUD sources (last-heard, live task,
        # alarms store) and hands the orb plain values. It runs
        # on the GUI thread by construction (QTimer), so it is
        # the same guarded hop as the status strip sink: no
        # worker thread ever touches the orb, and no store is
        # ever read cross-thread by the HUD.
        self._mini_orb_hud_timer = QTimer(self)
        self._mini_orb_hud_timer.setInterval(1000)
        self._mini_orb_hud_timer.timeout.connect(
            self._mini_orb_hud_refresh)
        self._mini_orb_hud_timer.start()
        self._mini_orb_hud_timer_totals = {}
        self._mini_orb_hud_prev_pending = set()

        # Wave 5 (N-01–N-04): the nudge + watching state the 1 s
        # refresh drives (see _mini_orb_nudge_refresh, called from
        # _mini_orb_hud_refresh on the same timer — one GUI-thread
        # timer, no new thread, no cross-thread reads).
        self._mini_orb_nudge_items = []
        self._mini_orb_nudge_waiting = False
        self._mini_orb_nudge_heard_at = 0.0
        self._mini_orb_watching = False
        self._mini_orb_fullscreen = False

        # P9 (P7 wiring owed): the mini orb is built after mute /
        # private / reduced-motion were last applied to the main
        # orb, so sync them now, and register the watchdog
        # listener so the degrade ladder reaches every target.
        self._sync_mini_orb_presentation()
        self._register_orb_degrade_listeners()

        self._start_routine_scheduler()
        self._init_watchers()

        self._briefing_timer = QTimer(self)
        self._briefing_timer.setInterval(60_000)
        self._briefing_timer.timeout.connect(lambda: self._check_briefing())
        self._briefing_timer.start()
        # Feels-alive pack (v2.5): calendar heads-ups poll on the
        # same minute beat as the briefing check.
        self._calendar_timer = QTimer(self)
        self._calendar_timer.setInterval(60_000)
        self._calendar_timer.timeout.connect(lambda: self._check_calendar_heads_up())
        self._calendar_timer.timeout.connect(lambda: self._check_meeting_warnings())
        self._calendar_timer.start()
        # NOSE N1 (v5.44): held watcher notices get their digest
        # when a call ends even if no new notice arrives to notice
        # the fact — poll the (cached, probeless) call state.
        self._call_digest_timer = QTimer(self)
        self._call_digest_timer.setInterval(30_000)
        self._call_digest_timer.timeout.connect(
            lambda: self._flush_held_call_notices())
        self._call_digest_timer.start()
        # One early check so a launch right at briefing time isn't
        # missed waiting for the first 60 s tick.
        QTimer.singleShot(5000, self._check_briefing)

        if config_spec.explicit("NOVA_START_MINIMIZED") == "1":
            # main.py shows the window right after __init__ returns;
            # hiding on the next event-loop turn avoids fighting that
            # show() — and the tray already exists by then.
            QTimer.singleShot(0, self._apply_minimized_start)
        elif bool(qsettings_get("onboarded", settings=self.settings)):
            # First-run users meet the mini orb after onboarding
            # (see _run_onboarding).
            self._maybe_show_mini_orb()
            # Rethink Build 3: the strip is the docked bottom row,
            # on by default — this restores the owner's choice
            # (hidden only when they hid it).
            self._maybe_show_status_strip()

        if bool(qsettings_get("presence/connect_on_launch", settings=self.settings)):
            QTimer.singleShot(800, self._connect_on_launch_once)

    def _report_mini_orb_unavailable(self, detail=None):
        """Surface a mini-orb construction failure: log it, put
        both toggles back to off so they match reality, and say
        so in plain words on the presence card and the Settings
        feedback line. Never raises."""
        if detail is not None:
            print(f"[Presence] mini orb unavailable: {detail}")
            self._mini_orb_error = str(detail)
        try:
            qsettings_set("presence/mini_orb", False,
                          settings=self.settings)
        except Exception:
            pass
        try:
            action = getattr(self, "tray_mini_action", None)
            if action is not None:
                action.setChecked(False)
            chk = getattr(self, "chk_mini_orb", None)
            if chk is not None and chk.isChecked():
                chk.blockSignals(True)
                chk.setChecked(False)
                chk.blockSignals(False)
        except Exception:
            pass
        message = ("The mini orb could not start, so it is off. "
                   "Restart VYUK to try again.")
        try:
            self._set_presence_status(message)
        except Exception:
            pass
        try:
            note = getattr(self, "_note_settings_feedback", None)
            if callable(note):
                note(message)
        except Exception:
            pass

    def _maybe_show_mini_orb(self):
        mini = getattr(self, "mini_orb", None)
        if mini is None:
            if bool(qsettings_get("presence/mini_orb",
                                   settings=self.settings)):
                self._report_mini_orb_unavailable()
            return
        if bool(qsettings_get("presence/mini_orb", settings=self.settings)):
            mini.show()

    def _build_docked_status_strip(self):
        """Build the docked status strip (rethink Build 3, §6.11):
        one dot + one word as the window's bottom row. The strip is
        built ONCE, here, as a child of the shell, and owned under
        ``self.vitals_strip`` — never ``self.status_strip``, which
        is the Home page's header cluster (the floating strip's old
        name collided with it and could never appear). Called from
        the shell's ``_build_ui`` after the page column."""
        strip = StatusStrip(parent=self.shell)
        self.vitals_strip = strip
        # Look-fix 2 (2026-11-24): the strip is built once, before
        # the first appearance pass when the window restores a Light
        # theme — theme it from the stored resolved theme now so
        # the word never paints house near-white on Light.
        try:
            _resolved = getattr(self, "_resolved_theme", None)
            if isinstance(_resolved, dict):
                strip.set_theme(_resolved)
        except Exception:  # noqa: BLE001 — appearance never breaks boot
            pass
        return strip

    def _maybe_show_status_strip(self):
        # Rethink Build 3: the strip is the docked bottom row, ON
        # by default (presence/status_strip default True). This
        # restores the owner's explicit choice at boot: the row is
        # hidden only when they hid it (checkbox / tray / tool).
        self._set_status_strip_visible(
            bool(qsettings_get("presence/status_strip", settings=self.settings)))

    def _ensure_status_strip(self):
        """Return the docked strip, building it lazily only when the
        shell never built it (headless / test windows). Returns None
        when it cannot be built — the caller reports that honestly
        instead of claiming a strip that does not exist."""
        strip = getattr(self, "vitals_strip", None)
        if strip is not None:
            return strip
        try:
            strip = StatusStrip()
        except Exception as exc:  # noqa: BLE001
            print(f"[Presence] status strip unavailable. {plain_error_text(exc)}")
            self.vitals_strip = None
            return None
        self.vitals_strip = strip
        return strip

    def _set_status_strip_visible(self, visible: bool):
        """Single funnel for status-strip visibility: persists the
        pref, shows/hides the docked row, and keeps the tray item +
        Settings checkbox in sync (the mini-orb funnel's shape)."""
        visible = bool(visible)
        if not self._settings_toggle_saved(
                "presence/status_strip", visible,
                getattr(self, "chk_status_strip", None),
                "the status strip switch"):
            return
        strip = self._ensure_status_strip() if visible else getattr(
            self, "vitals_strip", None
        )
        if strip is not None:
            strip.show() if visible else strip.hide()
        action = getattr(self, "tray_strip_action", None)
        if action is not None:
            action.setChecked(visible)  # setChecked never emits triggered
        chk = getattr(self, "chk_status_strip", None)
        if chk is not None and chk.isChecked() != visible:
            chk.blockSignals(True)
            chk.setChecked(visible)
            chk.blockSignals(False)

    def _on_status_strip_pref_toggled(self, enabled: bool):
        self._set_status_strip_visible(bool(enabled))

    def _status_strip_sink(self, action: str) -> dict:
        """Sink the funnel's status_strip tool calls (R8-6, yasb
        port) — the frame-sink seam's shape: the window owns the
        strip, so the window applies the action and VERIFIES it.
        Tool calls arrive off the GUI thread, so the apply hops to
        the event loop and this waits, bounded (2 s), for the
        outcome — a show that never made the strip visible is
        reported as a failure, never claimed."""
        app = QApplication.instance()
        gui_thread = app.thread() if app is not None else None
        if gui_thread is None or QThread.currentThread() is gui_thread:
            return self._apply_status_strip_sink(action)
        done = threading.Event()
        self._strip_sink_request = action
        self._strip_sink_result = None
        self._strip_sink_done = done
        QMetaObject.invokeMethod(
            self, "_drain_status_strip_sink", Qt.QueuedConnection
        )
        if not done.wait(timeout=2.0):
            return {
                "ok": False,
                "visible": False,
                "text": "",
                "error": "The status strip didn't respond in time.",
            }
        result = getattr(self, "_strip_sink_result", None)
        if not isinstance(result, dict):
            return {
                "ok": False,
                "visible": False,
                "text": "",
                "error": "The status strip didn't answer clearly.",
            }
        return result

    @Slot()
    def _drain_status_strip_sink(self) -> None:
        """Apply one queued strip action on the GUI thread."""
        action = getattr(self, "_strip_sink_request", "status")
        try:
            self._strip_sink_result = self._apply_status_strip_sink(action)
        except Exception as exc:  # noqa: BLE001 — a broken apply reads honest
            self._strip_sink_result = {
                "ok": False,
                "visible": False,
                "text": "",
                "error": f"The status strip failed. {plain_error_text(exc)}",
            }
        done = getattr(self, "_strip_sink_done", None)
        if done is not None:
            done.set()

    def _apply_status_strip_sink(self, action: str) -> dict:
        """Apply one strip action on the GUI thread and verify it —
        the window IS the record (A1-store): visibility is read back
        after the apply, never assumed from the request."""
        if action == "show":
            self._set_status_strip_visible(True)
        elif action == "hide":
            self._set_status_strip_visible(False)
        strip = getattr(self, "vitals_strip", None)
        visible = bool(strip is not None and strip.isVisible())
        if action == "show" and not visible:
            return {
                "ok": False,
                "visible": False,
                "text": "",
                "error": "The status strip didn't appear.",
            }
        if action == "hide" and visible:
            return {
                "ok": False,
                "visible": True,
                "text": "",
                "error": "The status strip is still showing.",
            }
        text = strip.state_word() if (strip is not None and visible) else ""
        return {"ok": True, "visible": visible, "text": text, "error": None}

    def _set_mini_orb_visible(self, visible: bool):
        """Single funnel for mini-orb visibility: persists the pref,
        shows/hides the orb, and keeps the tray item + Settings
        checkbox in sync."""
        visible = bool(visible)
        mini = getattr(self, "mini_orb", None)
        if visible and mini is None:
            self._report_mini_orb_unavailable()
            return
        if not self._settings_toggle_saved(
                "presence/mini_orb", visible,
                getattr(self, "chk_mini_orb", None),
                "the floating mini orb switch"):
            return
        if mini is not None:
            mini.show() if visible else mini.hide()
        action = getattr(self, "tray_mini_action", None)
        if action is not None:
            action.setChecked(visible)  # setChecked never emits triggered
        chk = getattr(self, "chk_mini_orb", None)
        if chk is not None and chk.isChecked() != visible:
            chk.blockSignals(True)
            chk.setChecked(visible)
            chk.blockSignals(False)

    def _mini_orb_activated(self):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------- Wave 1: Talk + Stop
    # PTT entry point (plan U-6, named): the window's own
    # _on_ptt_pressed / _on_ptt_released pair — the seam btn_mic
    # (window_shell_assistant.py) and the global-hotkey daemon
    # (window_services_trust.py: hotkey_daemon.on_ptt_start/stop)
    # both call — factored into _ptt_hold_press / _ptt_hold_release
    # (window_session_connection.py) so the orb's hold runs the same
    # primitives with hold semantics in either ears/ptt_mode. The
    # PushToTalk budget state rides alongside via
    # TurnSurfacesMixin.turn_ptt_pressed / turn_ptt_released
    # (window_turns.py; the mixin is in MainWindow's bases): the
    # press starts the 500 ms first-partial clock, the release ends
    # it. The hotkey daemon itself is NOT the seam — it owns the
    # OS-level key hold; a QWidget click must not fake a key event.
    # The mic open is what starts listening: the live session
    # streams mic audio whenever it is unmuted.
    def _mini_orb_is_connected(self) -> bool:
        """Connected, for the orb's talk path: the live session's own
        flag is the truth (the same signal _toggle_connection
        reads); a DISCONNECTED status line is a fast no. A session
        that cannot be read counts as disconnected — a click must
        never fake a listen (T-01)."""
        try:
            if ("DISCONNECTED" in str(
                    getattr(self, "_status_raw", "") or "").upper()):
                return False
        except Exception:  # noqa: BLE001 — fall through to the session
            pass
        try:
            return bool(getattr(live_session, "is_connected", False))
        except Exception:  # noqa: BLE001 — unreadable is disconnected
            return False

    def _mini_orb_interrupt_speech(self) -> None:
        """T-04: cut in-flight speech via the session's public seam
        (LiveSession.interrupt_in_flight — never raises, no-op when
        nothing is live)."""
        try:
            live_session.interrupt_in_flight()
        except Exception:  # noqa: BLE001 — the interrupt never breaks a tap
            pass

    def _mini_orb_say(self, text: str) -> None:
        """Speak a short orb confirmation in the PC's system voice
        (facade speak_text) — not the cloud brain, so it works with
        the brain down (S-02). A confirmation that cannot be spoken
        never breaks the tap that asked for it.

        Wave 2b: while a voice-routed dispatch runs, this method
        captures instead of speaking
        (``_mini_orb_voice_say_capture`` — a list, set by
        ``_mini_orb_voice_dispatch_now``). The captured lines are
        the dispatch's message, spoken once by the session in the
        brain voice — the outcome must never be spoken twice."""
        try:
            if not text:
                return
            capture = getattr(self, "_mini_orb_voice_say_capture", None)
            if capture is not None:
                capture.append(str(text))
                return
            from voice_assistant.core.gui_facade import speak_text as _speak

            _speak(str(text))
        except Exception:  # noqa: BLE001 — the tap already applied
            pass

    def _mini_orb_flash(self, note: str) -> None:
        """A transient one-line note on the orb's tooltip (S-01 /
        D-ORB-03): the painted state still follows the session, the
        words are a flash, not a state."""
        mini = getattr(self, "mini_orb", None)
        if mini is None:
            return
        try:
            mini.flash_status_note(note)
        except Exception:  # noqa: BLE001 — a note never breaks a tap
            pass

    def _mini_orb_live_coordinator(self):
        """The live TurnCoordinator, if one holds a task: the
        session's (stashed by handle_typed_turn) first, the window's
        own second. None when no turn ever built one — a tap then
        has no chain to stop."""
        try:
            coord = getattr(live_session, "_task_coordinator", None)
            if coord is not None:
                return coord
        except Exception:  # noqa: BLE001 — fall through to the window's
            pass
        return getattr(self, "_task_coordinator", None)

    # ------------------------------------------------- Wave 3: HUD feed
    # H-03 — the feed, named seams only (see core/mini_orb_hud.py):
    #   last-heard  <- _on_transcript, role "user" (BridgeSignals,
    #                  queued onto the GUI thread), stored on
    #                  self._mini_orb_last_heard;
    #   step+progress <- live coordinator live_task() (same lookup
    #                  as Stop), else the task ledger
    #                  data/task_ledger.json list_interrupted();
    #   timer       <- PF-22 AlarmStore via w7_wiring_daily
    #                  (DATA_DIR/daily_v562.json), pending only.
    # All three reads happen HERE, on the GUI thread, on the 1 s
    # timer started in _init_presence. The orb receives plain
    # values through MiniOrb.set_hud — never a store, never a
    # coordinator, never a cross-thread read.
    def _mini_orb_hud_refresh(self) -> None:
        """One 1 s HUD refresh. Never raises — a failed read
        leaves the last good HUD in place, never blanks it."""
        try:
            mini = getattr(self, "mini_orb", None)
            if mini is None or not mini.isVisible():
                return
            heard = getattr(self, "_mini_orb_last_heard", "") or ""
            step = getattr(self, "_mini_orb_last_step", "") or ""
            progress = None
            frac, label = self._mini_orb_hud_live_task()
            if frac is not None:
                progress = frac
                if label:
                    step = label
            # Timer ring (H-02): nearest pending alarm, with a
            # first-seen total per alarm id (core/mini_orb_hud).
            timer_label = None
            timer_frac = None
            try:
                from voice_assistant.core.mini_orb_hud import (
                    format_timer_label, timer_ring,
                    detect_fired_alarms)
                from voice_assistant.core.w7_wiring_daily import (
                    list_daily_alarms)
            except Exception:  # noqa: BLE001
                try:
                    from core.mini_orb_hud import (
                        format_timer_label, timer_ring,
                        detect_fired_alarms)
                    from core.w7_wiring_daily import list_daily_alarms
                except Exception:  # noqa: BLE001 — no timer ring
                    list_daily_alarms = None
            if list_daily_alarms is not None:
                try:
                    import datetime as _dt
                    alarms = list_daily_alarms(status=None)
                    fired = detect_fired_alarms(
                        getattr(self, "_mini_orb_hud_prev_pending", set()),
                        alarms)
                    self._mini_orb_hud_prev_pending = {
                        str(getattr(a, "id", "")) for a in alarms
                        if str(getattr(a, "status", "")) == "pending"}
                    for alarm in fired:
                        self._mini_orb_hud_timer_fired(alarm)
                    ring = timer_ring(
                        alarms, _dt.datetime.now(),
                        getattr(self, "_mini_orb_hud_timer_totals", {}))
                    if ring is not None:
                        timer_label = "%s · %s" % (
                            ring["label"],
                            format_timer_label(ring["remaining_s"]))
                        timer_frac = ring["fraction"]
                except Exception:  # noqa: BLE001 — a bad alarms read
                    pass  # leaves the last good timer ring in place
            mini.set_hud(heard=heard or None, step=step or None,
                         progress=progress,
                         timer_label=timer_label,
                         timer_frac=timer_frac)
            # Wave 5 (N-01–N-04): the nudge pulse + watching light
            # ride the same 1 s GUI-thread refresh — same guarded
            # hop, no second timer.
            self._mini_orb_nudge_refresh()
        except Exception:  # noqa: BLE001 — the refresh never breaks presence
            pass

    def _mini_orb_hud_live_task(self):
        """(fraction, current-step label) for the running job, or
        (None, ""). Live coordinator first (in-memory, same
        lookup as Stop); the ledger file second, for a task whose
        coordinator is gone (e.g. after a restart, still
        running in the file). Never raises."""
        try:
            from voice_assistant.core.mini_orb_hud import task_progress
        except Exception:  # noqa: BLE001
            try:
                from core.mini_orb_hud import task_progress
            except Exception:  # noqa: BLE001
                return None, ""
        try:
            coord = self._mini_orb_live_coordinator()
            if coord is not None:
                task = coord.live_task()
                if task is not None:
                    return task_progress(task)
        except Exception:  # noqa: BLE001 — fall through to the ledger
            pass
        try:
            from voice_assistant.core.brain.task_ledger import (
                TaskLedger, default_ledger_path)
        except Exception:  # noqa: BLE001
            try:
                from core.brain.task_ledger import (
                    TaskLedger, default_ledger_path)
            except Exception:  # noqa: BLE001 — no ledger fallback
                return None, ""
        try:
            summaries = TaskLedger(default_ledger_path()).list_interrupted()
            running = [s for s in summaries
                       if str(s.get("state", "")) == "running"]
            if running:
                # Most recently updated running task.
                running.sort(key=lambda s: str(s.get("updated_at") or ""))
                return task_progress(running[-1])
        except Exception:  # noqa: BLE001 — no ledger fallback
            pass
        return None, ""

    def _mini_orb_hud_timer_fired(self, alarm) -> None:
        """H-02: a pending alarm just fired — the ring clears,
        the orb pulses, VYUK says so. The label is allowlisted
        by set_hud_timer_fired; the alarm's message body is
        never shown or spoken here (H-04)."""
        try:
            mini = getattr(self, "mini_orb", None)
            if mini is not None:
                mini.set_hud_timer_fired(
                    str(getattr(alarm, "label", "") or "Timer"))
            self._mini_orb_say("Timer %s finished." % (
                str(getattr(alarm, "label", "") or "").strip()
                or "Timer"))
        except Exception:  # noqa: BLE001 — a fired notice never breaks the tick
            pass

    # -------------------------------------------- Wave 5: nudge + watch
    # N-01–N-04 (plan §1, decisions D-ORB-09/10/11). The logic
    # lives in core/mini_orb_nudge.py (pure); the window only
    # reads the named seams on the GUI thread and hands the orb
    # plain values — the same guarded hop as the HUD feed. The
    # orb NEVER arms watching (D-ORB-10): the only watch write
    # here is the disarm in _mini_orb_disarm_watch. Tap
    # precedence is documented once in core/mini_orb_nudge.py
    # and implemented once in _mini_orb_tap below.
    def _mini_orb_nudge_refresh(self) -> None:
        """One 1 s nudge + watching refresh. Never raises — a
        failed read leaves the last good pulse in place, never
        blanks it and never invents a waiting item."""
        mini = getattr(self, "mini_orb", None)
        if mini is None:
            return
        try:
            from voice_assistant.core.mini_orb_nudge import (
                collect_waiting as _collect,
                foreground_is_fullscreen as _is_full,
                may_pulse as _may_pulse,
                nudge_claimed_today as _claimed,
                today_iso as _today_iso)
        except Exception:  # noqa: BLE001
            try:
                from core.mini_orb_nudge import (
                    collect_waiting as _collect,
                    foreground_is_fullscreen as _is_full,
                    may_pulse as _may_pulse,
                    nudge_claimed_today as _claimed,
                    today_iso as _today_iso)
            except Exception:  # noqa: BLE001 — no nudge refresh
                return
        try:
            # N-03: the watching light renders the switchboard —
            # read-only here. The Settings toggle and the voice
            # disarm own the writes; this refresh never flips it.
            watching = False
            try:
                from voice_assistant.core.gui_facade import (
                    screen_watch as _sw)
                watching = bool(_sw.watch_enabled())
            except Exception:  # noqa: BLE001
                try:
                    from core.desktop.screen_watch import (
                        watch_enabled as _we)
                    watching = bool(_we())
                except Exception:  # noqa: BLE001 — unreadable is off
                    watching = False
            self._mini_orb_watching = watching
            try:
                mini.set_watching(watching)
            except Exception:  # noqa: BLE001 — the light stands
                pass
            # N-01: the waiting items — briefing (enabled, time
            # passed, unplayed today), reminders due today, missed
            # jobs from the engine's persisted log.
            today = _today_iso()
            briefing = None
            try:
                _settings = getattr(self, "settings", None)
                enabled = bool(qsettings_get(
                    "presence/briefing_enabled", settings=_settings))
                btime = str(qsettings_get(
                    "presence/briefing_time", settings=_settings)
                    or "07:30")
                try:
                    from voice_assistant.core.gui_facade import (
                        morning_briefing as _mb_claim)
                except Exception:
                    from core.gui_facade import (
                        morning_briefing as _mb_claim)
                briefing = {
                    "enabled": enabled,
                    "time": btime,
                    "claimed_today": (
                        _mb_claim.briefing_claimed_today(
                            settings=_settings)
                        or getattr(self, "_briefing_fired_date", None)
                        == today),
                }
            except Exception:  # noqa: BLE001 — no briefing source
                briefing = None
            waiting = _collect(now=None, briefing=briefing)
            self._mini_orb_nudge_items = list(
                (waiting or {}).get("items") or [])
            # N-04: fullscreen dims the orb even with nothing
            # waiting (the dim is about the orb, not the nudge);
            # may_pulse only judges fullscreen while items wait.
            full = False
            try:
                full, _reason = _is_full()
            except Exception:  # noqa: BLE001 — unreadable is not full
                full = False
            self._mini_orb_fullscreen = bool(full)
            try:
                mini.set_fullscreen_dim(bool(full))
            except Exception:  # noqa: BLE001 — the dim stands
                pass
            # N-01/N-04: pulse only for real waiting items, not
            # in quiet hours, not fullscreen, and never after the
            # day is claimed (dismissed / spoken / missed /
            # quiet — any outcome claims the day, D-ORB-09).
            try:
                claimed = bool(_claimed(today=today))
            except Exception:  # noqa: BLE001 — unreadable is unclaimed
                claimed = False
            try:
                decision = _may_pulse(waiting)
            except Exception:  # noqa: BLE001 — a failed decision is no pulse
                decision = {"pulse": False}
            pulse = bool((decision or {}).get("pulse")) and not claimed
            self._mini_orb_nudge_waiting = pulse
            try:
                first = (self._mini_orb_nudge_items[0]
                         if self._mini_orb_nudge_items else None)
                mini.set_nudge(pulse, label=str(
                    (first or {}).get("label") or "") if pulse else "")
            except Exception:  # noqa: BLE001 — the pulse stands
                pass
        except Exception:  # noqa: BLE001 — the refresh never breaks presence
            pass

    def _mini_orb_hear_nudge(self) -> bool:
        """N-02: speak the first waiting item — briefing first,
        then reminders, then missed jobs. The briefing plays
        through the real briefing pipeline (_play_briefing: the
        digest, spoken in the brain voice); a reminder / missed
        job speaks its allowlisted one-liner in the system voice
        (works with the brain down). Hearing claims NOTHING —
        only dismiss does — so the pulse stays until the user
        dismisses or the day is claimed another way. True when
        something was spoken / played."""
        items = list(getattr(self, "_mini_orb_nudge_items", None) or [])
        if not items:
            return False
        item = items[0]
        try:
            if str(item.get("kind") or "") == "briefing":
                self._play_briefing()
            else:
                text = str(item.get("speak") or item.get("label")
                           or "").strip()
                if not text:
                    return False
                self._mini_orb_say(text)
                try:
                    self._add_system(text)
                except Exception:  # noqa: BLE001 — the spoken line stands
                    pass
        except Exception:  # noqa: BLE001 — an unheard item is not heard
            return False
        self._mini_orb_nudge_heard_at = time.monotonic()
        self._mini_orb_flash("Heard — tap again to dismiss")
        return True

    def _mini_orb_dismiss_nudge(self) -> bool:
        """N-02 / D-ORB-09: dismiss = clear for today, recorded
        via claim_nudge_day (outcome "dismissed") — dismissed is
        recorded, never silently dropped. Clears the pulse and
        the heard clock even when the day was already claimed
        (the day is handled either way). True always: dismiss
        never fails into a re-pulsing orb."""
        try:
            from voice_assistant.core.mini_orb_nudge import (
                dismiss_nudge as _dismiss)
        except Exception:  # noqa: BLE001
            try:
                from core.mini_orb_nudge import (
                    dismiss_nudge as _dismiss)
            except Exception:  # noqa: BLE001 — no record to write
                _dismiss = None
        result = {}
        try:
            result = _dismiss() if _dismiss is not None else {}
        except Exception:  # noqa: BLE001 — the clear below still lands
            result = {}
        self._mini_orb_nudge_items = []
        self._mini_orb_nudge_waiting = False
        self._mini_orb_nudge_heard_at = 0.0
        mini = getattr(self, "mini_orb", None)
        if mini is not None:
            try:
                mini.set_nudge(False)
            except Exception:  # noqa: BLE001 — the flags already cleared
                pass
        if isinstance(result, dict) and result.get("already_claimed"):
            self._mini_orb_flash("Already handled today")
            self._mini_orb_say("That's already handled for today.")
        else:
            self._mini_orb_flash("Dismissed for today")
            self._mini_orb_say(
                "Dismissed. I won't bring it up again today.")
        return True

    def _mini_orb_disarm_watch(self) -> bool:
        """N-03 / D-ORB-10: tap disarms watching — instantly, and
        locally (the switchboard flip is in-process, so it works
        with the brain down). The orb NEVER arms watching: there
        is no code path here that sets watch on, and a tap while
        watching is off falls through to the normal tap rules.
        True when watching was on and the disarm landed."""
        if not getattr(self, "_mini_orb_watching", False):
            return False
        try:
            self._set_watch_mode(False, "mini-orb")
        except Exception:  # noqa: BLE001 — a failed flip is not a disarm
            return False
        self._mini_orb_watching = False
        mini = getattr(self, "mini_orb", None)
        if mini is not None:
            try:
                mini.set_watching(False)
            except Exception:  # noqa: BLE001 — the switchboard already flipped
                pass
        self._mini_orb_flash("Stopped watching")
        self._mini_orb_say("Stopped watching.")
        return True

    def _mini_orb_tap(self):
        """One resolved tap on the mini orb (T-01/T-04/S-01,
        D-ORB-02/03). The tap means what VYUK is doing right now —
        the orb itself only reports the gesture, the window decides:
        SPEAKING -> interrupt the speech (a second tap within 3 s
        stops the chain instead); a chain running -> stop it (local
        — checked before the connected check, so a stop still lands
        with the brain down, S-02); disconnected -> today's open +
        connect prompt, never a fake listen; LISTENING -> end the
        listen; otherwise -> start listening. The main window never
        opens for a talk / interrupt / stop tap."""
        now = time.monotonic()
        status = str(getattr(self, "_status_raw", "") or "").upper()
        if "SPEAKING" in status:
            self._mini_orb_interrupt_speech()
            last = float(
                getattr(self, "_mini_orb_last_interrupt_at", 0.0) or 0.0)
            self._mini_orb_last_interrupt_at = now
            if now - last <= _MINI_ORB_INTERRUPT_AGAIN_S:
                if not self._mini_orb_stop_chain():
                    self._mini_orb_nothing_running()
                return
            self._mini_orb_flash("Interrupted")
            return
        if self._mini_orb_stop_chain():
            return
        if not self._mini_orb_is_connected():
            self._mini_orb_activated()
            return
        # Wave 3 (H-01 / D-ORB-07) — TAP-EXPANDS vs TAP-TALKS, the
        # deliberate rule: a tap when IDLE expands the HUD instead
        # of starting a listen. Idle means exactly this: not
        # speaking (handled above), no chain running (stop_chain
        # just returned False), not listening, not thinking, and
        # connected (checked above — a disconnected tap still
        # opens the main window, T-01). The tap is consumed as an
        # expand ONLY when the HUD has something to show and is
        # not already expanded: a second tap while expanded falls
        # through to talk, and a tap with nothing to show talks
        # as before. Hover always expands (orb-side); tap expands
        # only here, in this one place, so the two can never
        # disagree about what a tap means.
        mini = getattr(self, "mini_orb", None)
        if "LISTENING" not in status and "THINKING" not in status:
            # Wave 5 (N-03, D-ORB-10) — watching on + idle tap =
            # disarm, never arm. This sits AFTER the SPEAKING /
            # chain / disconnected rules above, so an in-flight
            # interruption or a stop always wins over a disarm; a
            # tap with no Wave 1 job disarms. The full order is
            # documented once in core/mini_orb_nudge.py.
            if getattr(self, "_mini_orb_watching", False):
                if self._mini_orb_disarm_watch():
                    return
            # Wave 5 (N-02) — a tap within the dismiss window
            # after hearing a nudge dismisses it (recorded, never
            # silent); a tap while a nudge waits hears the first
            # item (briefing first). Both sit before the HUD
            # expand: a pulsing orb's tap is about the nudge, not
            # the panel. Dismiss-by-tap exists ONLY here — in any
            # other state the Wave 1 meaning wins, and right-click
            # -> Dismiss is the always-available path.
            heard_at = float(
                getattr(self, "_mini_orb_nudge_heard_at", 0.0) or 0.0)
            if heard_at and now - heard_at <= _MINI_ORB_NUDGE_DISMISS_S:
                self._mini_orb_dismiss_nudge()
                return
            if getattr(self, "_mini_orb_nudge_waiting", False):
                if self._mini_orb_hear_nudge():
                    return
            # Defensive by design: a mini without the HUD surface
            # (older stubs, tests) reads as "nothing to show" —
            # the tap talks, exactly as before Wave 3. The HUD
            # must never break a talk turn.
            try:
                _has = getattr(mini, "has_hud_content", None)
                _open = getattr(mini, "is_hud_expanded", None)
                if (mini is not None and callable(_has)
                        and callable(_open) and _has()
                        and not _open()):
                    mini.expand_hud()
                    return
            except Exception:  # noqa: BLE001 — fall through to talk
                pass
        # A tap within 3 s of an interrupt is a stop attempt, not a
        # new listen: with no chain running it says so (D-ORB-03)
        # instead of ending the listen or starting a turn.
        last_interrupt = float(
            getattr(self, "_mini_orb_last_interrupt_at", 0.0) or 0.0)
        if now - last_interrupt <= _MINI_ORB_INTERRUPT_AGAIN_S:
            self._mini_orb_nothing_running()
            return
        if "LISTENING" in status:
            self._mini_orb_end_listen()
            return
        self._mini_orb_click_talk()

    def _mini_orb_stop_chain(self) -> bool:
        """S-01/S-02, D-ORB-03/14: stop the running chain, if one is
        running. Local only — the coordinator and the token registry
        live in-process, so this works with the cloud brain down,
        the mic muted, and the main window hidden. cancel_task is
        the one seam (TurnCoordinator.cancel_task: the _cancelled
        flag + the live step tokens, bare-cancel semantics — no
        object, no extra words). True when a chain was running (the
        tap is consumed as a stop, even when the cancel itself was
        refused by a terminal race — that refusal is reported
        honestly, never silently turned into a talk turn). False
        when no chain is running at all."""
        coord = self._mini_orb_live_coordinator()
        task = None
        if coord is not None:
            try:
                task = coord.live_task()
            except Exception:  # noqa: BLE001 — no live task, no stop
                task = None
        if task is None:
            return False
        task_id = str(getattr(task, "id", "") or "")
        stopped = False
        try:
            stopped = bool(coord.cancel_task(task_id))
        except Exception:  # noqa: BLE001 — a failed cancel is a refusal
            stopped = False
        try:
            self._mini_orb_interrupt_speech()
        except Exception:  # noqa: BLE001 — the cut never breaks a stop
            pass
        if not stopped:
            # The coordinator refused: the task finished in the race
            # between live_task and cancel_task. Honest, never a
            # fake stop.
            self._mini_orb_flash("Already finished")
            try:
                self._add_system(
                    "Stop did not land — the task had already finished.")
            except Exception:  # noqa: BLE001 — the flash stands
                pass
            return True
        self._mini_orb_announce_stop(task_id)
        # D-ORB-14: a step that never checks its token keeps
        # running — verify the stop landed a little later, and say
        # so honestly if it did not.
        try:
            QTimer.singleShot(
                _MINI_ORB_STOP_VERIFY_MS,
                lambda: self._mini_orb_verify_stop(task_id))
        except Exception:  # noqa: BLE001 — the stop already landed
            pass
        return True

    def _mini_orb_verify_stop(self, task_id: str) -> None:
        """D-ORB-14 follow-up: a few seconds after a stop, is the
        task still running? A step that honours its token has ended
        by now (or is between steps); a step that never checks its
        token is still moving — the orb says so honestly instead of
        having pretended the stop worked. The wording stays
        uncertain on purpose: a slow-but-honouring step also still
        shows running at the check, so the message says "still
        finishing", never "ignored the stop" — that claim would
        need the token read, not the state read."""
        coord = self._mini_orb_live_coordinator()
        task = None
        if coord is not None:
            try:
                task = coord.get_task(str(task_id))
            except Exception:  # noqa: BLE001 — a missing task is done
                task = None
        if task is None:
            return
        if str(getattr(task, "state", "")) != "running":
            return
        self._mini_orb_flash("Stopped locally — step still running")
        try:
            self._add_system(
                "Stopped locally, but the running step is still "
                "finishing — a step that does not honour stop "
                "signals may keep working.")
        except Exception:  # noqa: BLE001 — the flash stands
            pass
        self._mini_orb_say("Stopped locally. The step is still finishing.")

    def _mini_orb_announce_stop(self, task_id: str) -> None:
        """The stopped confirmation (S-01): orb note + chat line +
        a short spoken "Stopped." Every leg is guarded — a
        confirmation that cannot be delivered never breaks the
        stop."""
        self._mini_orb_flash("Stopped")
        try:
            self._add_system("Stopped.")
        except Exception:  # noqa: BLE001 — the flash stands
            pass
        self._mini_orb_say("Stopped.")

    def _mini_orb_nothing_running(self) -> None:
        """D-ORB-03: a stop attempt with nothing running is a no-op
        that says so briefly — never a fake stop."""
        self._mini_orb_flash("Nothing running")
        self._mini_orb_say("Nothing running.")

    def _mini_orb_click_talk(self) -> None:
        """T-01: a resolved tap starts listening now, via the PTT
        path, without opening the main window. The mic opens (the
        PTT mic-open: _ptt_set_active) and the PushToTalk budget
        clock starts (turn_ptt_pressed, 500 ms first-partial
        budget). A click is not a hold: no _ptt_hold_active — the
        6 s wake window owns the end, so silence re-mutes exactly
        like after a wake word, and a live session owns the mic
        while it runs. No deliberate-mute check, deliberately: a
        tap is a physical PTT action like holding btn_mic, which
        also opens the mic over the mute button."""
        try:
            self._mark_session_provenance("user")
        except Exception:  # noqa: BLE001 — the mic open stands
            pass
        try:
            self._ptt_set_active(True)
        except Exception:  # noqa: BLE001 — the budget clock stands
            pass
        try:
            self.turn_ptt_pressed()
        except Exception:  # noqa: BLE001 — the wake window stands
            pass
        try:
            self._arm_wake_timeout()
        except Exception:  # noqa: BLE001 — the mic is already open
            pass

    def _mini_orb_ptt_press(self) -> None:
        """T-02: press-and-hold holds the mic open. The hold-mode
        PTT seam (_ptt_hold_press — the primitives btn_mic and the
        global hotkey daemon use) plus the PushToTalk budget clock
        (turn_ptt_pressed). Disconnected: open + connect prompt,
        never a fake listen. Hold semantics in either ears/ptt_mode:
        the orb's hold never flips the user's toggle state."""
        if not self._mini_orb_is_connected():
            self._mini_orb_activated()
            return
        try:
            self._ptt_hold_press()
        except Exception:  # noqa: BLE001 — the budget clock stands
            pass
        try:
            self.turn_ptt_pressed()
        except Exception:  # noqa: BLE001 — the hold stands
            pass
        self._mini_orb_ptt_open = True

    def _mini_orb_ptt_release(self) -> None:
        """T-02: release ends the turn — the hold-mode release seam
        (_ptt_hold_release) plus the PushToTalk release. A no-op
        when the orb never opened the mic (e.g. the press was
        disconnected). When the mic was already open by toggle, the
        hold only borrowed it: the flag clears, the toggle's mic
        stays open."""
        if not getattr(self, "_mini_orb_ptt_open", False):
            return
        self._mini_orb_ptt_open = False
        try:
            if getattr(self, "_ptt_toggled_on", False):
                self._ptt_hold_active = False
            else:
                self._ptt_hold_release()
        except Exception:  # noqa: BLE001 — the budget release stands
            pass
        try:
            self.turn_ptt_released()
        except Exception:  # noqa: BLE001 — the release already landed
            pass

    def _mini_orb_end_listen(self) -> None:
        """A tap while LISTENING ends the listen instead of stacking
        a second turn: the orb-opened mic closes again. (Not in the
        plan's letter — T-04/S-01 cover SPEAKING and chains; a tap
        mid-listen with no other meaning has to end the listen, or
        the user who tapped to talk and changed their mind waits out
        the 6 s wake window.) The flash is the whole confirmation —
        speaking over a cut mic would restart what the tap ended."""
        try:
            self._ptt_hold_active = False
        except Exception:  # noqa: BLE001 — the mic close stands
            pass
        try:
            if not getattr(self, "_ptt_toggled_on", False):
                self._ptt_set_active(False)
        except Exception:  # noqa: BLE001 — the flag clear stands
            pass
        try:
            self.turn_ptt_released()
        except Exception:  # noqa: BLE001 — the listen already ended
            pass
        self._mini_orb_flash("Stopped listening")

    # --------------------------------------------- Wave 2: Drop + Pointer
    # D-01/D-02 + P-01/P-02 (plan §1, decisions D-ORB-04/05).
    # The orb only reports gestures and drops; the window decides:
    # a drop is read (read-only, no confirm needed) and its receipt
    # is spoken + flashed; a pointer candidate is ASKED, never
    # armed here; voice "there" arms directly (the spoken command
    # is the confirmation); "click there" runs the ladder inside
    # the armed region.
    def _mini_orb_drop_files(self, paths) -> None:
        """D-01/D-02: one dropped file per receipt — read by type
        (core/mini_orb_drop.handle_drop), spoken + flashed, never
        silent, never a fake success. A flagged file (its content
        tries to instruct VYUK) is read as data only: the receipt
        names the flag, a chat line records it, and nothing in the
        file is obeyed. Anything beyond reading (indexing, sending,
        acting) is NOT done here — that asks first, by voice, with
        the file named."""
        try:
            from voice_assistant.core.mini_orb_drop import (
                handle_drop as _handle_drop)
        except Exception:  # noqa: BLE001
            try:
                from core.mini_orb_drop import (
                    handle_drop as _handle_drop)
            except Exception as exc:  # noqa: BLE001 — the drop is
                # refused honestly rather than swallowed
                self._mini_orb_say(
                    "I couldn't read that drop — the drop reader "
                    "failed to load.")
                self._mini_orb_flash("Drop reader unavailable")
                print(f"[Presence] drop reader unavailable: {exc!r}")
                return
        for path in paths or []:
            try:
                result = _handle_drop(str(path))
            except Exception as exc:  # noqa: BLE001 — one bad drop
                # never breaks the rest
                self._mini_orb_say(
                    "I couldn't read %s." % str(path).split("/")[-1])
                print(f"[Presence] drop failed: {exc!r}")
                continue
            receipt = str(result.get("receipt") or "")
            self._mini_orb_say(receipt)
            self._mini_orb_flash(receipt[:120])
            if result.get("flagged"):
                try:
                    self._add_system(
                        "Dropped file flagged — it tries to instruct "
                        "me (%r), so I read it as data only and did "
                        "nothing with it." % result["flagged"])
                except Exception:  # noqa: BLE001 — the receipt stands
                    pass

    def _mini_orb_pointer_candidate(self, win) -> None:
        """P-01: a drag ended over a DIFFERENT window — ask "look
        here?", never arm. The candidate waits 30 s for the answer
        (voice "yes, look here" via _mini_orb_answer_pointer_ask,
        or the menu's "Look here" row); silence lapses it."""
        self._mini_orb_pointer_pending = {
            "window": dict(win) if isinstance(win, dict) else {},
            "at": time.monotonic(),
        }
        title = str((win or {}).get("title") or "this window")
        self._mini_orb_say(
            "Look here — watch %s?" % title)
        self._mini_orb_flash("Look here? %s" % title)

    def _mini_orb_pointer_pending_valid(self) -> bool:
        """A pending candidate still inside its 30 s answer window.
        An expired one is cleared, never armed late."""
        pending = getattr(self, "_mini_orb_pointer_pending", None)
        if not isinstance(pending, dict) or not pending.get("window"):
            return False
        if time.monotonic() - float(pending.get("at") or 0.0) > 30.0:
            self._mini_orb_pointer_pending = None
            mini = getattr(self, "mini_orb", None)
            if mini is not None:
                try:
                    mini.set_pointer_candidate(None)
                except Exception:  # noqa: BLE001
                    pass
            return False
        return True

    def _mini_orb_arm_pointer(self, win) -> bool:
        """Arm a window as the vision target — the shared arming
        step for the drag-confirm and voice "there" paths. The
        frame source must be REAL first (has_frames, the D-22-1
        rule): a window that yields no frames is refused, never
        claimed as watched. Returns True when armed."""
        try:
            from voice_assistant.core.mini_orb_pointer import (
                OrbVisionTarget as _Target,
                set_active_target as _set_active)
        except Exception:  # noqa: BLE001
            try:
                from core.mini_orb_pointer import (
                    OrbVisionTarget as _Target,
                    set_active_target as _set_active)
            except Exception as exc:  # noqa: BLE001
                self._mini_orb_say("I couldn't arm the pointer — "
                                   "the pointer module failed to load.")
                print(f"[Presence] pointer unavailable: {exc!r}")
                return False
        try:
            target = _Target.from_window(win)
        except Exception as exc:  # noqa: BLE001 — bad window dict
            self._mini_orb_say("I couldn't point at that window.")
            print(f"[Presence] bad pointer window: {exc!r}")
            return False
        ok, reason, _shape = target.has_frames()
        if not ok:
            self._mini_orb_say(
                "I can't see %s — %s, so I'm not watching it."
                % (target.title or "that window", reason))
            self._mini_orb_flash("Can't see %s"
                                 % (target.title or "that window"))
            return False
        _set_active(target)
        mini = getattr(self, "mini_orb", None)
        if mini is not None:
            try:
                mini.set_pointer_target({
                    "rect": target.rect, "title": target.title,
                    "handle": target.handle})
            except Exception:  # noqa: BLE001 — the arm stands
                pass
        self._mini_orb_say("Watching %s." % target.describe())
        return True

    def _mini_orb_confirm_pointer(self) -> bool:
        """The menu's "Look here" row (and the confirm leg of the
        voice ask): arm the pending candidate, or say so when
        there is none / it lapsed."""
        if not self._mini_orb_pointer_pending_valid():
            self._mini_orb_say("There's nothing to look at right now.")
            return False
        pending = self._mini_orb_pointer_pending
        self._mini_orb_pointer_pending = None
        mini = getattr(self, "mini_orb", None)
        if mini is not None:
            try:
                mini.set_pointer_candidate(None)
            except Exception:  # noqa: BLE001
                pass
        return self._mini_orb_arm_pointer(pending["window"])

    def _mini_orb_answer_pointer_ask(self, utterance: str):
        """The voice answer to "look here?": True = armed, False =
        declined, None = no ask pending (or it lapsed). A bare
        "yes" confirms — watching is a plain action kind
        (turn_machine_input.accepts_confirmation), not an
        irreversible one, so no restatement is needed. A "no"
        clears the candidate and says so."""
        if not self._mini_orb_pointer_pending_valid():
            return None
        try:
            from voice_assistant.core.gui_facade import (
                accepts_confirmation as _accepts)
        except Exception:  # noqa: BLE001
            try:
                from core.brain.turn_machine_input import (
                    accepts_confirmation as _accepts)
            except Exception:  # noqa: BLE001 — no confirm vocabulary:
                # a bare yes/no word check, never a silent arm
                text = str(utterance or "").strip().lower()
                if text.startswith("yes"):
                    return self._mini_orb_confirm_pointer()
                if text.startswith("no"):
                    self._mini_orb_pointer_pending = None
                    self._mini_orb_say("Okay, not watching.")
                    return False
                return None
        if _accepts(utterance, "watch"):
            return self._mini_orb_confirm_pointer()
        lowered = str(utterance or "").strip().lower()
        if lowered.startswith("no") or "don't" in lowered:
            self._mini_orb_pointer_pending = None
            mini = getattr(self, "mini_orb", None)
            if mini is not None:
                try:
                    mini.set_pointer_candidate(None)
                except Exception:  # noqa: BLE001
                    pass
            self._mini_orb_say("Okay, not watching.")
            return False
        return None

    def _mini_orb_point_here(self) -> bool:
        """Voice "there" (D-ORB-05): arm the window under the orb's
        current position. No drag involved, and the spoken command
        itself is the confirmation — so this arms directly (after
        the frame check), unlike a drag-drop, which asks first."""
        mini = getattr(self, "mini_orb", None)
        if mini is None:
            self._mini_orb_say("There's no orb to point from.")
            return False
        try:
            from voice_assistant.core.mini_orb_pointer import (
                point_here as _point_here)
        except Exception:  # noqa: BLE001
            try:
                from core.mini_orb_pointer import (
                    point_here as _point_here)
            except Exception as exc:  # noqa: BLE001
                self._mini_orb_say("I couldn't point — the pointer "
                                   "module failed to load.")
                print(f"[Presence] pointer unavailable: {exc!r}")
                return False
        try:
            from gui.mini_orb import SIZE as _SIZE
        except Exception:  # noqa: BLE001
            _SIZE = 92
        centre = (mini.pos().x() + _SIZE // 2,
                  mini.pos().y() + _SIZE // 2)
        finder = getattr(mini, "window_at_fn", None)
        target, reason = _point_here(centre, window_at_fn=finder)
        if target is None:
            self._mini_orb_say(reason)
            self._mini_orb_flash("Nothing to point at")
            return False
        # point_here already resolved the window; arm it through
        # the shared step (frame check + orb state + announce).
        return self._mini_orb_arm_pointer({
            "left": target.rect[0], "top": target.rect[1],
            "width": target.rect[2] - target.rect[0],
            "height": target.rect[3] - target.rect[1],
            "title": target.title, "handle": target.handle})

    def _mini_orb_click_there(self, target_text: str,
                              confirm: bool = False) -> dict:
        """P-02: "click there" inside the armed vision target — the
        ladder (core/mini_orb_pointer.click_in_region), spoken.
        A raw-coordinate or consequential pick comes back as an ask:
        it is spoken, remembered for 30 s, and only clicks when the
        voice answer confirms it (see _mini_orb_answer_click_ask)."""
        try:
            from voice_assistant.core.mini_orb_pointer import (
                click_in_region as _click_in_region)
        except Exception:  # noqa: BLE001
            try:
                from core.mini_orb_pointer import (
                    click_in_region as _click_in_region)
            except Exception as exc:  # noqa: BLE001
                self._mini_orb_say("I couldn't click there — the "
                                   "pointer module failed to load.")
                print(f"[Presence] pointer unavailable: {exc!r}")
                return {"status": "refuse",
                        "reason": "pointer module unavailable"}
        try:
            result = _click_in_region(str(target_text or ""),
                                      confirm=bool(confirm))
        except Exception as exc:  # noqa: BLE001 — a click failure
            # is reported, never claimed
            result = {"status": "refuse",
                      "reason": "the click failed (%s)" % exc}
        status = result.get("status")
        if status == "clicked":
            label = result.get("label") or str(target_text or "there")
            self._mini_orb_say("Clicked %s." % label)
            self._mini_orb_flash("Clicked %s" % label)
            self._mini_orb_click_pending = None
        elif status == "ask":
            self._mini_orb_click_pending = {
                "target": str(target_text or ""), "at": time.monotonic(),
            }
            self._mini_orb_say(str(result.get("announce") or
                                   "Confirm before I click that."))
            self._mini_orb_flash("Confirm click?")
        else:
            self._mini_orb_say(
                "I couldn't click there — %s."
                % str(result.get("reason") or "no reason given"))
            self._mini_orb_flash("Couldn't click")
        return result

    def _mini_orb_answer_click_ask(self, utterance: str):
        """The voice answer to a "click there" ask: True = clicked,
        False = declined, None = no ask pending (or it lapsed)."""
        pending = getattr(self, "_mini_orb_click_pending", None)
        # Wave 2b fix: the pending state is the DICT's presence,
        # not the target's truthiness. A bare "click there" asks
        # with an EMPTY target (the raw point), and the old
        # `not pending.get("target")` read that as "no ask
        # pending" — so the ask could never be confirmed and a
        # "yes" fell through to the model. The dict is only ever
        # set in the ask branch, so "target" in pending is the
        # pending test; "" is a legitimate target here.
        if not isinstance(pending, dict) or "target" not in pending:
            return None
        if time.monotonic() - float(pending.get("at") or 0.0) > 30.0:
            self._mini_orb_click_pending = None
            return None
        try:
            from voice_assistant.core.gui_facade import (
                accepts_confirmation as _accepts)
        except Exception:  # noqa: BLE001
            try:
                from core.brain.turn_machine_input import (
                    accepts_confirmation as _accepts)
            except Exception:  # noqa: BLE001
                _accepts = None
        confirmed = False
        if _accepts is not None:
            confirmed = bool(_accepts(utterance, "click"))
        elif str(utterance or "").strip().lower().startswith("yes"):
            confirmed = True
        if confirmed:
            target_text = pending["target"]
            self._mini_orb_click_pending = None
            result = self._mini_orb_click_there(target_text,
                                                confirm=True)
            return result.get("status") == "clicked"
        lowered = str(utterance or "").strip().lower()
        if lowered.startswith("no") or "don't" in lowered:
            self._mini_orb_click_pending = None
            self._mini_orb_say("Okay, not clicking.")
            return False
        return None

    def _mini_orb_clear_pointer(self) -> None:
        """The menu's "Stop watching" row: disarm the vision target
        (D-ORB-10 — the orb disarms watching; it never arms it
        silently, and arming stays an explicit confirm / "there")."""
        try:
            from voice_assistant.core.mini_orb_pointer import (
                clear_active_target as _clear)
        except Exception:  # noqa: BLE001
            try:
                from core.mini_orb_pointer import (
                    clear_active_target as _clear)
            except Exception:  # noqa: BLE001 — the orb state still clears
                _clear = None
        if _clear is not None:
            try:
                _clear()
            except Exception:  # noqa: BLE001
                pass
        mini = getattr(self, "mini_orb", None)
        if mini is not None:
            try:
                mini.set_pointer_target(None)
            except Exception:  # noqa: BLE001
                pass
        self._mini_orb_say("Stopped watching.")

    # ----------------------------------- Wave 4: context quick actions
    # C-01–C-03 (plan §1, decision D-ORB-08). The orb reports the
    # foreground app and which row was picked; the window decides
    # and speaks. Talk is a tap that only talks (the Stop row is
    # separate, so Talk never stops a chain by accident);
    # disconnected Talk opens + prompts to connect, never a fake
    # listen (T-01). Stop is the same local stop as a tap (S-01).
    def _mini_orb_chain_running(self) -> bool:
        """True while a chain is running — the menu's Stop row
        only shows then. The coordinator's live task is the truth;
        an unreadable coordinator reads as not running."""
        coord = self._mini_orb_live_coordinator()
        if coord is None:
            return False
        try:
            return coord.live_task() is not None
        except Exception:  # noqa: BLE001 — no live task, no Stop row
            return False

    def _mini_orb_menu_talk(self) -> None:
        """The menu's "Talk to VYUK" row: start listening now, like
        a tap that only talks. Disconnected opens the main window
        with the connect prompt instead — never a fake listen."""
        if not self._mini_orb_is_connected():
            self._mini_orb_activated()
            return
        self._mini_orb_click_talk()

    def _mini_orb_menu_stop_chain(self) -> None:
        """The menu's "Stop" row: the same local stop as a tap
        (S-01/D-ORB-03). The row only shows while a chain runs; a
        race that leaves nothing running says so instead of
        faking a stop."""
        if not self._mini_orb_stop_chain():
            self._mini_orb_nothing_running()

    def _mini_orb_context_action(self, action_id, foreground=None) -> None:
        """Run one context row (C-02) through core/mini_orb_context
        and speak + flash the outcome — never silence, never a
        fake success. A summary also lands in chat, so it survives
        the spoken flash. An unknown row id is refused by name."""
        try:
            from voice_assistant.core.mini_orb_context import (
                read_document_aloud as _read_aloud,
                reflex_start as _reflex_start,
                reflex_stop as _reflex_stop,
                save_document as _save,
                summarise_page as _summarise)
        except Exception:  # noqa: BLE001
            try:
                from core.mini_orb_context import (
                    read_document_aloud as _read_aloud,
                    reflex_start as _reflex_start,
                    reflex_stop as _reflex_stop,
                    save_document as _save,
                    summarise_page as _summarise)
            except Exception as exc:  # noqa: BLE001 — the action is
                # refused honestly rather than swallowed
                self._mini_orb_say(
                    "I couldn't run that — the context actions "
                    "failed to load.")
                print(f"[Presence] context actions unavailable: {exc!r}")
                return
        fg = foreground if isinstance(foreground, dict) else {}
        action = str(action_id or "")
        try:
            if action == "summarise-page":
                result = _summarise()
            elif action == "save-document":
                result = _save()
            elif action == "read-aloud":
                result = _read_aloud(fg)
            elif action == "reflex-start":
                result = _reflex_start(str(fg.get("game") or ""))
            elif action == "reflex-stop":
                result = _reflex_stop()
            else:
                self._mini_orb_say(
                    "I don't know that menu action — %s." % action)
                return
        except Exception as exc:  # noqa: BLE001 — a failed action
            # is reported, never swallowed
            self._mini_orb_say("That didn't work — %s." % exc)
            print(f"[Presence] context action {action!r} failed: {exc!r}")
            return
        message = str((result or {}).get("message") or "")
        if not message:
            message = "Done."
        self._mini_orb_say(message)
        self._mini_orb_flash(message[:120])
        if action == "summarise-page" and result.get("ok"):
            try:
                self._add_system(message)
            except Exception:  # noqa: BLE001 — the spoken summary stands
                pass

    # --------------------------------------- Wave 2b: voice routing
    # The deterministic matcher (core/mini_orb_voice.py) calls this
    # one dispatch; the dispatch calls the Wave 2 mixin methods
    # above — it does not re-implement them. Two rules the dispatch
    # owns: (1) the call runs on the GUI thread (the mixin reads
    # mini.pos and sets tooltips — the sessions call from their
    # executor threads, never the GUI thread); (2) the mixin's
    # spoken lines are captured, not spoken (see _mini_orb_say),
    # so the session speaks the outcome exactly once.
    def _mini_orb_voice_dispatch(self, action, arg=None) -> dict:
        """Run one voice-routed mini-orb action; returns
        ``{"handled": bool, "said": [str, ...]}``. Never raises —
        a failed dispatch reads as not handled, and the turn
        falls through to the model."""
        try:
            app = QApplication.instance()
            if (app is not None
                    and QThread.currentThread() is app.thread()):
                return self._mini_orb_voice_dispatch_now(action, arg)
            box: dict = {}
            done = threading.Event()

            def _run():
                try:
                    box["out"] = self._mini_orb_voice_dispatch_now(
                        action, arg)
                except Exception as exc:  # noqa: BLE001 — boxed
                    box["error"] = exc
                finally:
                    done.set()

            # The receiver is the window itself, so the callable
            # runs on the GUI thread (verified offscreen: a worker
            # thread posts, the GUI thread runs it).
            QTimer.singleShot(0, self, _run)
            if not done.wait(timeout=30.0):
                return {"handled": False, "said": [],
                        "error": "gui hop timed out"}
            if "error" in box:
                raise box["error"]
            out = box.get("out")
            if isinstance(out, dict):
                return out
            return {"handled": False, "said": []}
        except Exception as exc:  # noqa: BLE001 — never break a turn
            print(f"[Presence] mini-orb voice dispatch failed: {exc!r}")
            return {"handled": False, "said": [], "error": plain_error_text(exc)}

    def _mini_orb_voice_dispatch_now(self, action, arg=None) -> dict:
        """The dispatch itself, on the GUI thread. The capture list
        is set for exactly this call and cleared in the finally —
        a tap's confirmation landing mid-call would be captured
        instead of spoken, and then spoken by the session as the
        turn's message; the window is a second, never silence."""
        said: list = []
        self._mini_orb_voice_say_capture = said
        try:
            if action == "point":
                self._mini_orb_point_here()
                return {"handled": True, "said": said}
            if action == "click":
                self._mini_orb_click_there(arg if arg is not None
                                           else "")
                return {"handled": True, "said": said}
            if action == "answer":
                # Which pending ask a "yes"/"no" answers. The words
                # disambiguate first: "look"/"watch" names the
                # pointer ask, "click" names the click ask — so
                # "yes, look here" never confirms a click just
                # because the click ask is also pending. A bare
                # "yes"/"no" answers the most recent ask, which is
                # the click ask (it was asked last). Either answer
                # method returns None when its ask is not pending
                # (and does nothing), so probing in order is safe;
                # handled is False only when NEITHER ask is pending,
                # and the turn falls through.
                lowered = str(arg or "").strip().lower()
                words = set(lowered.replace(",", " ").split())
                names_pointer = bool(words & {"look", "watch"})
                names_click = "click" in words
                if names_pointer and not names_click:
                    order = ("pointer", "click")
                else:
                    order = ("click", "pointer")
                for which in order:
                    if which == "click":
                        answered = self._mini_orb_answer_click_ask(
                            arg or "")
                    else:
                        answered = self._mini_orb_answer_pointer_ask(
                            arg or "")
                    if answered is not None:
                        return {"handled": True, "said": said}
                return {"handled": False, "said": said}
            return {"handled": False, "said": said}
        finally:
            self._mini_orb_voice_say_capture = None

    def _apply_minimized_start(self):
        # Autostart launch (--minimized): tray + mini orb only.
        if getattr(self, "tray", None) is None:
            # No tray to minimise to — keep the window reachable.
            self._maybe_show_mini_orb()
            self._maybe_show_status_strip()
            return
        self.hide()
        self._maybe_show_mini_orb()
        self._maybe_show_status_strip()

    def _connect_on_launch_once(self):
        if live_session.is_connected:
            return
        if self.worker is not None and self.worker.is_alive():
            return
        # SPEAKER-LOCK (v5.45): connect-on-launch is an AUTO start,
        # not a user start — call _start_connection directly (its
        # guards cover the checks above) so provenance records
        # "auto" instead of riding the Connect button's user path.
        self._start_connection()

    def _start_routine_scheduler(self):
        try:
            from voice_assistant.core.gui_facade import RoutineScheduler  # Phase 3 B1b: moved to core/brain/
        except Exception:  # noqa: BLE001
            self._routine_scheduler = None
            return
        try:
            sched = RoutineScheduler(
                on_fire=lambda routine: self.signals.routine_due.emit(routine))
            sched.start()
            self._routine_scheduler = sched
        except Exception as exc:  # noqa: BLE001
            print(f"[Presence] routine scheduler unavailable. {plain_error_text(exc)}")
            self._routine_scheduler = None
