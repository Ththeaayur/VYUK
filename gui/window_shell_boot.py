"""Shell boot sequence (GAPS-28, G-V7) — moved verbatim from
gui/window_shell_frame.py.

The 1,018-line shell frame held the boot sequence inline; the
sequence is one coherent group (create ONE BootSequence, tick one
stage per timer fire, skip on Escape), so it lives here as
``ShellBootMixin`` and ``ShellFrameMixin`` inherits it. Move-only:
no method body changed, no call site changed. The wiring test
(tests/test_boot_sequence_wiring.py) reads this file for the
method sources and window_shell_frame.py for ``__init__``.
"""

from __future__ import annotations

from .plain_error import plain_error_text
import threading

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut


class _VoiceProbeDone(QObject):
    """The cross-thread seam for the deferred voice probe: the
    probe runs in a daemon thread and its verdict crosses back
    to the GUI thread as a queued signal (a QTimer.singleShot
    issued from the worker thread would bind to that thread,
    which runs no event loop, and never fire)."""

    done = Signal(object)


# ------------------------------------------------------- D-INST-06
# The voice stage's first probe can take up to 5 s
# (VOICE_PROBE_TIMEOUT_S in core/desktop/boot_sequence.py) — it
# must never run on the boot tick. _deferred_voice_stages()
# rebuilds the stage list with the voice stage's check replaced
# by a fast placeholder (_make_deferred_voice_check): the tick
# records "unchecked — voice probe deferred" at once, and the
# real probe runs once, in a daemon thread, behind first paint.
# When it lands, _apply_deferred_voice_result() writes the real
# verdict into the stage record the driver owns and refreshes
# the shell's boot_report on the GUI thread. The 10-stage shape
# is unchanged (pending is still 10 at start, one tick still
# advances exactly one stage); only the probe's timing moves.
# A skipped boot never applies a late probe result.
def _apply_deferred_voice_result(shell, holder, result):
    """Write a finished deferred voice probe into the boot
    record. ``holder`` is the {"sequence": ...} dict the
    placeholder check closed over; ``result`` is the probe's
    verdict dict. Never raises; a skipped boot, a missing
    sequence, or a malformed result simply applies nothing."""
    try:
        sequence = holder.get("sequence") if isinstance(
            holder, dict) else None
        if sequence is None:
            return
        if getattr(sequence, "skipped", False):
            return
        if getattr(shell, "_boot_sequence", None) is not sequence:
            return
        if not isinstance(result, dict):
            return
        verdict = result.get("verdict")
        if verdict not in ("ready", "degraded", "failed",
                           "skipped", "unchecked"):
            verdict = "failed"
            result = dict(result)
            result["reason"] = (
                "voice probe returned unknown verdict "
                "%r" % (result.get("verdict"),))
        stages = getattr(sequence, "_stages", None)
        if not isinstance(stages, list):
            return
        voice_stage = None
        for stage in stages:
            if isinstance(stage, dict) and stage.get("id") == "voice":
                voice_stage = stage
                break
        if voice_stage is None:
            return
        voice_stage["verdict"] = verdict
        voice_stage["reason"] = str(result.get("reason") or "")
        voice_stage["checked"] = bool(result.get("checked", True))
        voice_stage["detail"] = {
            k: v for k, v in result.items()
            if k not in ("verdict", "reason", "checked")}
        try:
            log = getattr(sequence, "_log", None)
            if isinstance(log, list):
                line = "[voice] %s" % verdict
                if voice_stage["reason"]:
                    line += " — %s" % voice_stage["reason"]
                log.append(line + " (deferred probe)")
        except Exception:  # noqa: BLE001 — the log is a nicety
            pass
        try:
            shell.boot_report = sequence.report()
        except Exception:  # noqa: BLE001 — the report refresh is best-effort
            pass
        try:
            from voice_assistant.core.gui_facade import (
                senses_log as _senses)
            _senses.append_event(
                "boot",
                "[voice] %s — %s (deferred probe)"
                % (verdict, voice_stage["reason"]))
        except Exception:  # noqa: BLE001 — logging never breaks boot
            pass
        try:
            update = getattr(shell, "_update_boot_screen", None)
            if callable(update):
                update()
        except Exception:  # noqa: BLE001 — the repaint is best-effort
            pass
    except Exception:  # noqa: BLE001 — the probe result is a nicety
        pass


def _make_deferred_voice_check(shell, holder, original_check):
    """The fast placeholder check for the voice stage.

    The first call schedules the real probe exactly once, in a
    daemon thread, and returns at once with an "unchecked"
    verdict — the tick never blocks on the probe. When the
    probe lands, its verdict crosses back to the GUI thread on
    the emitter's ``done`` signal (created here, on the GUI
    thread, and kept alive in ``holder``) for
    _apply_deferred_voice_result, connected queued so the
    apply can only ever run on the emitter's thread. If the
    emitter cannot be created or the emit fails, the verdict
    is dropped and the stage stays honestly "unchecked" —
    applying inline would run it on the probe thread, where
    the shell repaint touches Qt widgets. Never raises."""
    state = {"scheduled": False}
    try:
        emitter = _VoiceProbeDone()
        emitter.done.connect(
            lambda result: _apply_deferred_voice_result(
                shell, holder, result),
            Qt.ConnectionType.QueuedConnection)
        holder["emitter"] = emitter
    except Exception:  # noqa: BLE001 — no emitter, verdict is dropped
        emitter = None

    def _run_probe():
        try:
            outcome = original_check()
        except Exception as exc:  # noqa: BLE001 — the reason IS the report
            outcome = {"verdict": "failed", "reason": plain_error_text(exc),
                       "checked": True}
        if emitter is not None:
            try:
                emitter.done.emit(outcome)
            except Exception:  # noqa: BLE001 — dropped, never inline
                pass

    def _check():
        if not state["scheduled"]:
            state["scheduled"] = True
            try:
                threading.Thread(target=_run_probe, daemon=True).start()
            except Exception:  # noqa: BLE001 — the probe stays deferred
                pass
        return {"verdict": "unchecked",
                "reason": ("voice probe deferred — running after "
                           "first paint"),
                "checked": False}

    return _check


def _deferred_voice_stages(boot_mod, shell):
    """The default 10 stages with the voice stage's check
    replaced by the deferred placeholder (D-INST-06). Returns
    (stages, holder); the holder gains {"sequence": ...} once
    the driver constructs the sequence. Raises on any failure
    — the caller falls back to a plain BootSequence()."""
    stages = boot_mod.default_stages()
    holder: dict = {}
    for stage in stages:
        if isinstance(stage, dict) and stage.get("id") == "voice":
            original = stage["check"]
            stage["check"] = _make_deferred_voice_check(
                shell, holder, original)
            break
    return stages, holder


class ShellBootMixin:
    """The boot-sequence group of ShellFrameMixin (see module docstring)."""

    # ------------------------------------------------- boot sequence
    # B-R1-4w: the ONE call site for the adewaskar boot
    # sequence (core/desktop/boot_sequence.py, B-R1-4).
    #
    # LOPHOLE FAMILY — "the wiring lies, or the wiring blocks":
    # a boot that starts but never ticks (created and then
    # forgotten — the user never sees it); a boot that blocks
    # startup (the driver waits for the sequence before showing
    # the window — a slow check holds the whole product
    # hostage); a boot that cannot be skipped (no way past it
    # when it wedges); a boot that replaces the onboarding (the
    # Terms gate is bypassed — a compliance hole); a boot that
    # double-runs (the sequence starts twice — two boots, two
    # greetings).
    #
    # ONE design closes the class: ONE call site. The driver
    # creates ONE BootSequence at startup (_start_boot_sequence
    # is idempotent — a second call returns the existing
    # sequence, never a second one) and ticks it from a timer
    # (one stage per _tick_boot_sequence call, never a blocking
    # wait — the window is already shown and the event loop
    # runs between ticks, so the first reply is never held for
    # the sequence). The sequence is skippable (Escape, wired
    # below, ends it cleanly and records it). The onboarding
    # runs exactly as before (the boot never reads or writes
    # the onboarded setting and never calls _run_onboarding).
    #
    # RENDERING (R7-2 — the later render batch has landed):
    # each verdict line goes to the senses timeline + print —
    # the capability-probes posture (main.py:184), report-only,
    # never a block — and the full report is kept on
    # self.boot_report for the driver to read. The boot is NOT
    # rendered through _on_status: a boot status would falsely
    # clear the session-liveness probe (window_session_status
    # .py: "any status proves the worker loop is alive" — the
    # boot is not the worker). The visual boot is the splash
    # (gui/window_widgets_splash.py SplashIgnition, first paint
    # since Phase 2): these methods are its seam — _show /
    # _update push the report into the splash's Details view
    # and wire its Skip button to the skip path below. The old
    # BootScreen overlay (gui/boot_screen.py) is retired as
    # first paint; the class stays importable (its own suite
    # pins show/hide/paint) and the Settings "Show the boot
    # screen" key keeps its stored value, but nothing shows
    # the overlay at startup any more. The method names are
    # kept as they are — test_gaps28 pins them on this mixin.
    #
    # TICK BOUND (honest): one tick runs one stage check. Nine
    # stages are cheap status reads; the voice stage's first
    # probe can take up to 5 s (VOICE_PROBE_TIMEOUT_S in the
    # module, cached per interpreter after) — so since Phase 2
    # (D-INST-06) the voice stage runs a fast placeholder on
    # its tick and the real probe runs once, in a daemon
    # thread, behind first paint (see the module-level
    # helpers above). One long tick never holds the boot, and
    # the boot budget is the 10 cheap ticks only.
    #
    # SKIP (Escape): a QShortcut on this shell (WidgetShortcut,
    # the default) — it fires only while the shell has focus.
    # While the onboarding modal is up, focus is in the modal
    # and Escape belongs to the modal; once it is dismissed,
    # Escape skips the boot. The shortcut is disabled the
    # moment the boot completes or is skipped, so Escape never
    # keeps firing afterwards.
    #
    # Rejected alternatives (recorded):
    # * Creating the sequence and never ticking it (a dead boot).
    # * A blocking wait for the sequence (a slow check holds
    #   startup hostage).
    # * An unskippable boot (a wedge).
    # * Replacing the onboarding with the boot (a compliance hole).
    # * Allowing a second start (two boots, two greetings).
    # * Rendering through _on_status (a boot status would
    #   falsely clear the session-liveness probe).
    _BOOT_TICK_MS = 250

    def _start_boot_sequence(self):
        """Create the ONE boot sequence and start its timer.
        Idempotent: a second call returns the existing
        sequence, never a second one. Returns the sequence,
        or None when it could not be created (startup survives
        — the boot is a ritual, never a gate). The timer ticks
        one stage per fire; nothing here waits for the
        sequence, so the first reply is never held for it."""
        existing = getattr(self, "_boot_sequence", None)
        if existing is not None:
            return existing
        try:
            from voice_assistant.core.gui_facade import (
                boot_sequence as _boot_mod)
            # D-INST-06: the voice stage's probe runs behind
            # first paint (see the module helpers) — the boot
            # budget is the 10 cheap ticks only. A build that
            # cannot be deferred falls back to the plain
            # sequence (correct, just slower on its voice tick).
            try:
                _stages, _holder = _deferred_voice_stages(
                    _boot_mod, self)
                sequence = _boot_mod.BootSequence(stages=_stages)
                _holder["sequence"] = sequence
            except Exception:  # noqa: BLE001 — plain sequence stands
                sequence = _boot_mod.BootSequence()
        except Exception as exc:  # noqa: BLE001 — startup survives
            print(f"[boot] could not start: {exc}")
            return None
        self._boot_sequence = sequence
        try:
            self.boot_report = sequence.report()
        except Exception:
            self.boot_report = {}
        try:
            timer = QTimer(self)
            timer.setInterval(self._BOOT_TICK_MS)
            timer.timeout.connect(self._tick_boot_sequence)
            self._boot_timer = timer
            timer.start()
        except Exception as exc:  # noqa: BLE001 — startup survives
            print(f"[boot] could not start the tick timer: {exc}")
            self._boot_timer = None
        try:
            shortcut = QShortcut(QKeySequence("Escape"), self)
            shortcut.activated.connect(self._skip_boot_sequence)
            self._boot_skip_shortcut = shortcut
        except Exception:  # noqa: BLE001 — skip is a nicety
            self._boot_skip_shortcut = None
        # Phase 2: feed the splash (first paint) the current
        # report for its Details view and wire its Skip button
        # to the skip path — it reads self.boot_report, never
        # the status channel (a boot status would falsely clear
        # the session-liveness probe). Guarded: a partial shell
        # (the wiring test's fake shell binds only the five
        # wiring methods) must still boot.
        try:
            self._show_boot_screen()
        except Exception:  # noqa: BLE001 — the boot never breaks startup
            pass
        return sequence

    def _boot_screen_widget(self):
        """The boot surface: since Phase 2 the splash
        (SplashIgnition, first paint — created by the frame
        during construction), not the retired BootScreen
        overlay. Returns the splash widget or None when there
        is none (startup survives — the boot is a ritual,
        never a gate). The name is kept — test_gaps28 pins it
        on this mixin."""
        try:
            return getattr(self, "_splash", None)
        except Exception:  # noqa: BLE001 — no surface, plain boot
            return None

    def _show_boot_screen(self):
        """Hand the current report to the splash's Details view
        and wire the splash's Skip button to the shell's own
        skip path (the same method the Escape shortcut calls).
        Never raises. The splash is already showing (the frame
        showed it during construction); nothing here shows a
        second surface."""
        try:
            screen = self._boot_screen_widget()
            if screen is None:
                return
            try:
                setter = getattr(screen, "set_boot_report", None)
                if callable(setter):
                    setter(getattr(self, "boot_report", None))
            except Exception:  # noqa: BLE001 — Details is a nicety
                pass
            try:
                wiring = getattr(screen, "set_skip_callback", None)
                if callable(wiring):
                    wiring(self._skip_boot_sequence)
            except Exception:  # noqa: BLE001 — Skip still dismisses
                pass
        except Exception:  # noqa: BLE001 — the boot never breaks startup
            pass

    def _update_boot_screen(self):
        """Repaint the splash's Details view with the latest
        report (called once per tick, while the splash is
        visible). Never raises."""
        try:
            screen = self._boot_screen_widget()
            if screen is None:
                return
            try:
                visible = screen.isVisible()
            except Exception:  # noqa: BLE001 — repaint anyway
                visible = True
            if not visible:
                return
            setter = getattr(screen, "set_boot_report", None)
            if callable(setter):
                setter(getattr(self, "boot_report", None))
        except Exception:  # noqa: BLE001
            pass

    def _hide_boot_screen(self):
        """Dismiss the boot surface (completion or skip). Since
        Phase 2 the splash dismisses itself on its own timers
        (or on Skip / click / key), so there is no overlay to
        hide — this is a no-op kept for the callers and for
        the test_gaps28 pin. Never raises."""
        return None

    def _tick_boot_sequence(self):
        """Run ONE boot stage and record its verdict. Stops
        the timer and the skip shortcut the moment the
        sequence completes; a tick failure stops the timer
        cleanly instead of wedging the loop. Never raises."""
        sequence = getattr(self, "_boot_sequence", None)
        if sequence is None:
            return
        try:
            verdict = sequence.advance()
        except Exception as exc:  # noqa: BLE001 — never wedge
            print(f"[boot] tick failed, stopping the boot: {exc}")
            verdict = None
            self._stop_boot_timer()
            return
        if verdict is None:
            self._finish_boot_sequence()
            return
        # A-13: a malformed verdict dict (missing 'id' /
        # 'verdict', or not a dict at all) must not raise out
        # of the timer slot — read with .get and fall back to a
        # plain repr of the verdict.
        try:
            _vid = verdict.get("id", "?") \
                if isinstance(verdict, dict) else "?"
            _vtext = verdict.get("verdict", "") \
                if isinstance(verdict, dict) else ""
            _reason = verdict.get("reason") \
                if isinstance(verdict, dict) else None
            line = (f"[{_vid}] {_vtext}"
                    + (f" — {_reason}" if _reason else ""))
        except Exception:  # noqa: BLE001 — never wedge the boot
            line = f"[{verdict!r}]"
        print(f"[boot] {line}")
        try:
            from voice_assistant.core.gui_facade import senses_log as _senses
            _senses.append_event("boot", line)
        except Exception:  # noqa: BLE001 — logging never breaks boot
            pass
        try:
            self.boot_report = sequence.report()
        except Exception:
            self.boot_report = {}
        if sequence.complete:
            self._finish_boot_sequence()
        else:
            # Phase 2: refresh the splash Details with the latest
            # report (guarded — a partial shell must still tick).
            try:
                self._update_boot_screen()
            except Exception:  # noqa: BLE001
                pass

    def _skip_boot_sequence(self):
        """End the boot cleanly (the Escape user action): every
        remaining stage is marked skipped, the report records
        that the boot was skipped, and the greeting names only
        what was checked before the skip. Returns the report,
        or None when no boot exists. Never raises."""
        sequence = getattr(self, "_boot_sequence", None)
        if sequence is None:
            return None
        try:
            report = sequence.skip()
        except Exception as exc:  # noqa: BLE001 — skip must not raise
            print(f"[boot] skip failed: {exc}")
            try:
                # A-13: the skip-path report() is unguarded —
                # a broken sequence must not raise out of skip.
                report = sequence.report()
            except Exception:  # noqa: BLE001 — skip must not raise
                report = None
        self._stop_boot_timer()
        self.boot_report = report
        # Phase 2: the splash dismisses itself; _hide is a no-op
        # (the skip is clean — the report records that the boot
        # was skipped). Guarded: a partial shell must still skip.
        try:
            self._hide_boot_screen()
        except Exception:  # noqa: BLE001
            pass
        greeting = report.get("greeting", "") \
            if isinstance(report, dict) else ""
        print(f"[boot] skipped — {greeting}")
        try:
            from voice_assistant.core.gui_facade import senses_log as _senses
            _senses.append_event(
                "boot", f"skipped — {greeting}")
        except Exception:  # noqa: BLE001 — logging never breaks boot
            pass
        return report

    def _finish_boot_sequence(self):
        """The boot is complete: stop the timer and the skip
        shortcut, keep the final report, and log the greeting
        (the reactor beat — it names only what was actually
        checked). Never raises."""
        self._stop_boot_timer()
        sequence = getattr(self, "_boot_sequence", None)
        if sequence is None:
            return
        try:
            self.boot_report = sequence.report()
        except Exception:
            self.boot_report = {}
        # Phase 2: the splash dismisses itself; _hide is a no-op
        # (guarded — a partial shell must still finish).
        try:
            self._hide_boot_screen()
        except Exception:  # noqa: BLE001
            pass
        greeting = self.boot_report.get("greeting", "") \
            if isinstance(self.boot_report, dict) else ""
        print(f"[boot] {greeting}")
        try:
            from voice_assistant.core.gui_facade import senses_log as _senses
            _senses.append_event("boot", greeting)
        except Exception:  # noqa: BLE001 — logging never breaks boot
            pass

    def _stop_boot_timer(self):
        """Stop the tick timer and disable the skip shortcut.
        Best-effort, never raises — called on completion,
        on skip, and on a tick failure."""
        timer = getattr(self, "_boot_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:  # noqa: BLE001 — teardown is best-effort
                pass
        shortcut = getattr(self, "_boot_skip_shortcut", None)
        if shortcut is not None:
            try:
                shortcut.setEnabled(False)
            except Exception:  # noqa: BLE001 — teardown is best-effort
                pass

