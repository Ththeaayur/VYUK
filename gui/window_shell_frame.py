# Refactor Phase 1 step 5: ShellMixin panel mixin, moved verbatim from gui/window_shell.py.
from .accessibility import install_accessibility
from .plain_error import plain_error_text
from .window_widgets import (
    _ASSETS,
    BridgeSignals,
    BackendWorker,
    AppShell,
    TitleBar,
    WaveformWidget,
    MiniEq,
    ThinkingDots,
    _ActivitySparkline,
    _ComposerEdit,
    ChatBubble,
    CommandPalette,
    SplashIgnition,
)
from .style import (
    ACCENT,
    AMBER,
    BG,
    DANGER,
    LINE_SUBTLE,
    PREMIUM_STYLE,
    SURFACE_2,
    TEXT,
    TEXT_FAINT,
    TEXT_MUTED,
    TYPE_CARD_TITLE,
    TYPE_TITLE,
    RADIUS_BTN,
    load_bundled_fonts,
)
from .sounds import Earcons
from .mini_orb import MiniOrb
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSplitter,
    QSplitterHandle,
    QStackedLayout,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QRectF,
    QSize,
    QThread,
    Qt,
    QTimer,
    Signal,
)
from voice_assistant.core.gui_facade import qsettings_get, qsettings_store
from .breakpoints import (
    COMPACT_WIDTH,
    RAIL_WIDTH,
    WINDOW_MINIMUM,
    chat_floor_for,
    chat_target,
    default_window_size,
    hero_min_width_for,
    stage_floor_for,
)
from voice_assistant.core.gui_facade import audio_manager
from voice_assistant.core.gui_facade import config
from .icons import make_icon
import threading
from .design_system.palette import parse_color, with_alpha
from .touch_scroll import enable_touch_scrolling
from .window_shell_boot import ShellBootMixin  # GAPS-28 (G-V7): boot group

# E-F103 (2026-11-20): screen-share hides below this panel
# width (was 380) — at the 400 px default panel the button took
# 54 px the composer input needs: the full placeholder is 195 px
# in Sora 13 px and the input only shows ~106 px with the button
# present, so the mic instruction never read. The action stays
# reachable from the header overflow menu (same handler, same
# menu entry — see _show_header_overflow_menu).
_DOCK_NARROW_WIDTH = 420
# UI rethink Build 1: below this panel width Dictate collapses to
# icon-only (its label is what squeezed the input to "cta" on the
# old 300 px panel). The width is a panel width, not a window width.
_DICTATE_TEXT_WIDTH = 420
# E-F103 (2026-11-20): below this panel width Dictate hides
# entirely — at the 300 px panel floor even its 48 px icon-only
# form leaves the input at its 120 px minimum and the shortened
# placeholder (112 px) still wraps. Dictation stays reachable
# via Ctrl+D (the tooltip says so); the mic button, the primary
# voice control, stays visible.
_DICTATE_HIDE_WIDTH = 380


def _hud_pin_owner(obj):
    """The class that owns the chat pin for this window, or None.

    Wide-chat Windows fix (2026-12-02): the Home HUD mixin sits
    first in ShellMixin's bases, so its _fix_chat_width /
    _apply_breakpoint_tier normally win the MRO — but the frame
    versions still exist, and any explicit call to them (or a
    future caller that reaches the frame body) applies the old
    300 px chat floor and un-pins the wide chat. When the HUD
    has built (_home_stage exists) and the MRO resolves the pin
    to a class other than this frame mixin, that class owns the
    pin and the frame methods must delegate to it instead of
    running the old body. Returns None when the HUD has not
    built (other pages / pre-HUD states) or no other class owns
    the pin — then the old frame body is the correct fallback.
    """
    if getattr(obj, "_home_stage", None) is None:
        return None
    for cls in type(obj).__mro__:
        if "_fix_chat_width" in cls.__dict__:
            return cls if cls is not ShellFrameMixin else None
    return None


class ShellFrameMixin(ShellBootMixin):
    """The shell frame. The boot-sequence group lives in
    gui/window_shell_boot.py (ShellBootMixin, GAPS-28 G-V7) and
    is inherited here — same methods, same MRO position for
    every caller."""

    def closeEvent(self, event):  # noqa: N802 — Qt naming
        """Closing the window quits the app (run #25 field bug,
        2026-12-08): the mini orb defaults ON, so it stays a
        visible top-level window after the main window closes
        and Qt never quits — vyuk.exe keeps running invisibly,
        holds the single-instance lock, and the next launch can
        only show "already running" with no way back (the orb
        itself is not visible on the owner's PC). Hide the orb
        and the tray icon first, run the full teardown through
        super().closeEvent (the watchers mixin later in the MRO),
        then quit explicitly. Never raises: a failed hide or
        teardown step must not strand the process."""
        try:
            mini = getattr(self, "mini_orb", None)
            if mini is not None:
                mini.hide()
        except Exception:  # noqa: BLE001 — hide never blocks quit
            pass
        try:
            tray = getattr(self, "tray", None)
            if tray is not None:
                tray.hide()
        except Exception:  # noqa: BLE001 — hide never blocks quit
            pass
        try:
            super().closeEvent(event)
        except Exception:
            pass
        event.accept()
        QApplication.quit()

    def __init__(self, service_host=None):
        super().__init__()
        install_accessibility(QApplication.instance())
        # GAPS-28 (G-V8): the background services' lifecycle owner.
        # main.py passes the process-wide host; a window built
        # without one (tests, old call sites) builds its own
        # lazily in _start_background_services.
        self.service_host = service_host
        self.setWindowTitle(config.assistant_name)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # UI breakpoints slice (2026-10-30): the S5 floors are now
        # the COMFORT tier, not the hard minimum. Comfort derivation
        # (unchanged): sidebar 220 + assistant-page margins 56
        # (28 + 28) + stage 420 + splitter handle 12 + chat 300 =
        # 1008. Narrow derivation: the stage floor relaxes to 320
        # (hero minimum with it, 400 -> 320 — the orb visualizer's
        # own floor) so 220 + 56 + 320 + 12 + 300 = 908, which fits
        # the 200%-on-1080p logical width (960) and, with the
        # 500 px height floor, both measured compact work areas
        # (1366x768@125% ~1092x576, 200%@1080p ~960x516). Sidebar,
        # chat floor, composer floors, and palette cap/clamp are
        # unchanged at every tier; nothing collapses, no drawer
        # (the drawer decision, delegated on measurements, is NO
        # DRAWER — the tiered floors + scroll-safe pages solve
        # every measured failure). The default is clamped to the
        # available geometry, so 1920x1080@125% still opens at
        # exactly 1108x750 (1108 - 220 - 56 - 12 = 820 = stage 420
        # + chat 400) while compact displays get a fitting
        # default; Qt clamps any below-minimum default up to the
        # (908, 500) minimum, which still fits those work areas.
        self.setMinimumSize(*WINDOW_MINIMUM)
        # Phase 19 item 11 (D1): the window accepts dropped files.
        # The drop sets the current-file context (core/file_qa) and
        # VYUK acknowledges by voice; the USE of the file is voice,
        # the handoff is the mouse gesture — the voice-alone bar
        # applies to the use, not the handoff.
        self.setAcceptDrops(True)
        _avail = None
        try:
            _screen = QGuiApplication.primaryScreen()
            if _screen is not None:
                _avail = _screen.availableGeometry()
        except Exception:  # noqa: BLE001 — no screen, use default
            _avail = None
        if _avail is not None:
            self.resize(*default_window_size(_avail.width(),
                                             _avail.height()))
        else:
            self.resize(1108, 750)
        # v3.0: register the bundled font faces (Sora / Orbitron /
        # Share Tech Mono — Inter was removed) before the stylesheet
        # is applied. Idempotent; the
        # app entry point does this too — whichever runs first wins.
        load_bundled_fonts()
        self.setStyleSheet(PREMIUM_STYLE)

        self.settings = qsettings_store()
        # SENSES v5.16: the saved appearance (theme / text size /
        # density) takes over from the static default sheet.
        self._apply_appearance()

        self.signals = BridgeSignals()
        self.signals.status_changed.connect(self._on_status)
        self.signals.transcript_received.connect(self._on_transcript)
        self.signals.transcript_chunk_received.connect(
            self._on_transcript_chunk)
        self.signals.tool_executed.connect(self._on_tool)
        self.signals.scheduler_trigger.connect(self._on_scheduler_trigger)
        self.signals.clipboard_content.connect(self._on_clipboard_content)
        self.signals.wake_word_triggered.connect(self._on_wake_word_activated)
        self.signals.diagnosis_ready.connect(self._show_diagnosis)
        self.signals.brain_check_completed.connect(self._set_brain_status)
        self.signals.brain_setup_progress.connect(self._set_brain_status)
        self.signals.brain_setup_completed.connect(self._on_local_setup_completed)
        # v3.2: the setup banner rides the same download emissions.
        self.signals.brain_setup_progress.connect(
            lambda *_: self._refresh_setup_banner())
        self.signals.brain_setup_completed.connect(
            lambda *_: self._refresh_setup_banner())
        self.signals.routine_due.connect(self._on_routine_due)
        self.signals.routine_result.connect(self._on_routine_result)
        self.signals.watcher_event.connect(self._on_watcher_event)
        # v5.48 (programme items 19b/21): capture indicator + plugin
        # trust results land on the GUI thread through the bridge,
        # like every other worker-thread surface above.
        self.signals.capture_indicator_changed.connect(
            self._render_capture_indicator)
        # v5.49 (programme item 35): suggestion cards + (items
        # 29/32) headless plan progress for the goal pill.
        self.signals.suggestion_received.connect(
            self._on_suggestion_received)
        # v5.57.1 (item 7): suggestion Act outcomes land here.
        self.signals.suggestion_act_completed.connect(
            self._on_suggestion_act_completed)
        self.signals.plan_progress_line.connect(self._update_goal_pill)
        self.signals.plugin_trust_notice.connect(self._add_system)
        # Chatfix H1: a failed typed send lands as a system line.
        self.signals.typed_send_failed.connect(self._on_typed_send_failed)
        self.signals.plugin_trust_pinned.connect(
            self._on_plugin_trust_pinned)
        self.signals.world_status.connect(self._on_world_status)
        self.signals.browser_enable_completed.connect(
            self._on_browser_enable_completed)
        # Build Phase 1 (Ask about my screen): the typed-chat
        # screen-Q&A answer lands here, on the GUI thread.
        self.signals.screen_qa_completed.connect(
            self._on_screen_qa_completed)
        # Build Phase 2 (Ask about my files): the typed-chat
        # file-Q&A answer lands here, on the GUI thread.
        self.signals.file_qa_completed.connect(
            self._on_file_qa_completed)
        # Build Phase 4 (Meeting copilot, live layer): the
        # typed-chat mid-meeting answer lands here, on the GUI
        # thread.
        self.signals.meeting_qa_completed.connect(
            self._on_meeting_qa_completed)
        # Build Phase 5 (Study buddy wiring): the typed-chat
        # study answer lands here, on the GUI thread.
        self.signals.study_qa_completed.connect(
            self._on_study_qa_completed)
        # Build Phase 8 (Phone Link calling): the typed-chat
        # "call X on my phone" payload lands here, on the GUI
        # thread — the slot asks the confirm dialog, then dials.
        self.signals.phone_link_completed.connect(
            self._on_phone_link_completed)
        # Build Phase 9b (Composition + voice): the typed-chat
        # "play Minesweeper" payload lands here, on the GUI
        # thread — the slot asks the confirm dialog, then starts
        # the session; live progress lines land on the status
        # signal.
        self.signals.game_play_completed.connect(
            self._on_game_play_completed)
        self.signals.game_play_status.connect(
            self._on_game_play_status)
        self.signals.key_test_completed.connect(self._on_key_test_completed)
        self.signals.groq_key_test_completed.connect(self._on_groq_key_test_completed)
        self.signals.byok_key_test_completed.connect(self._on_byok_key_test_completed)
        self.signals.gemini_signin_completed.connect(self._on_gemini_signin_completed)
        self.signals.update_check_completed.connect(self._on_update_check_completed)
        self.signals.update_stage_completed.connect(self._on_update_stage_completed)

        self.worker: BackendWorker | None = None
        # v5.42 (Truth, E1): this window owns the brain session, so
        # it registers the frame sink the screenshot tools use to
        # actually show the model a frame (see _deliver_tool_frame
        # beside _send_screen_capture); cleared again in closeEvent.
        try:
            from voice_assistant.core.gui_facade import set_frame_sink  # Phase 4 S1b INTENTIONAL: handlers split to funnel

            set_frame_sink(self._deliver_tool_frame)
        except Exception:  # noqa: BLE001 — no sink registered only
            pass  # means tools honestly report no viewer; never fatal
        # R8-6 (yasb port): the same seam for the status strip — this
        # window owns the strip, so it registers the sink the
        # status_strip tool calls (see _status_strip_sink in
        # window_memory_presence.py); cleared again in closeEvent.
        try:
            from voice_assistant.core.gui_facade import set_status_strip_sink

            set_status_strip_sink(self._status_strip_sink)
        except Exception:  # noqa: BLE001 — no sink registered only
            pass  # means the tool honestly reports no strip; never fatal
        # v5.48 (programme item 21): the capture indicator — while
        # any capture is live the pill beside the watch pill says
        # so (see _on_capture_indicator / _render_capture_indicator).
        try:
            from voice_assistant.core.gui_facade import capture_guard

            capture_guard.set_indicator_listener(
                self._on_capture_indicator)
        except Exception:  # noqa: BLE001 — indicator is a display
            pass  # extra; its absence never blocks a capture
        # v5.53 (F2): the play_music continuity recheck announces
        # a cut-off stream into chat. Proactive core lines ride
        # the watcher-event seam (chat + senses timeline + the
        # notices gates), the same road watcher notices take.
        try:
            from voice_assistant.core.gui_facade import music_player

            music_player.set_announce_hook(
                lambda message: self.signals.watcher_event.emit(
                    "music", message))
        except Exception:  # noqa: BLE001 — the announcement is
            pass  # an extra; its absence never blocks playback
        # v5.53 (F6): the microphone silence escalation speaks
        # in chat — a default mic that opens but captures only
        # silence is announced (with the Windows privacy
        # check), as is the fall-through to the next device.
        # Same watcher-event seam as the music lines.
        try:
            from voice_assistant.core.gui_facade import audio as _audio_core

            _audio_core.set_announce_hook(
                lambda message: self.signals.watcher_event.emit(
                    "microphone", message))
        except Exception:  # noqa: BLE001 — the announcement is
            pass  # an extra; its absence never blocks audio
        # v5.48 (programme item 19b): the plugin trust prompt's
        # NON-BLOCKING adapter, registered BEFORE _build_ui runs
        # plugin discovery for the Skills page, so an untrusted
        # plugin found there is queued for the deferred ask instead
        # of stalling startup on a prompt (see
        # _plugin_trust_prompt_adapter).
        self._plugin_trust_queue: list = []
        self._plugin_trust_lock = threading.Lock()
        self._plugin_trust_thread = None
        self._plugin_trust_asking = False
        try:
            from voice_assistant.core.gui_facade import plugin_loader

            plugin_loader.set_trust_prompt_handler(
                self._plugin_trust_prompt_adapter)
        except Exception:  # noqa: BLE001 — no adapter registered
            pass  # means unlisted plugins refuse, the safe default
        self._plugins: list[dict] = []
        # v5.49 (programme item 35): the live suggestion cards,
        # keyed by suggestion id — {card, act, dismiss, status}
        # per card, so Act/Dismiss resolve the card in place.
        self._suggestion_cards: dict = {}
        # v5.49 (programme item 35): the suggestion listener —
        # registered ONCE at window start; deliveries arrive on
        # watcher threads, so the listener only marshals the
        # record over the bridge signal. The Settings suggestion
        # controls are applied to core.brain.suggestions in the same
        # breath (its configure_suggestions accessors).
        try:
            from voice_assistant.core.gui_facade import suggestions as _sug_mod  # Phase 3 B1b: moved to core/brain/

            _sug_mod.register_suggestion_listener(
                lambda record: self.signals.suggestion_received.emit(
                    record))
        except Exception:  # noqa: BLE001 — no listener means
            pass  # suggestions still record/act headlessly
        self._apply_suggestion_settings()
        self._transcript_history: list[dict] = []
        self._connected = False
        self._status_raw = ""
        self._status_caption = ""
        # Deaf-session watch (v5.37): while a session is live a
        # 2 s timer polls audio_manager.mic_status(); a stream
        # that stays "silent" for 20 s puts a plain-words hint on
        # the caption label (once per episode) and restores the
        # caption when the mic recovers or the session ends.
        self._deaf_since: float | None = None
        self._deaf_hint_active = False
        self._deaf_hint_text = ""
        self._deaf_saved_caption: str | None = None
        self._tick = 0
        self._last_error_sound = 0.0
        self._last_nova_bubble: ChatBubble | None = None
        self._page_anim = None
        # Premium Wave 2 motion state: the running page transition
        # (a QParallelAnimationGroup), its slide helper + target page,
        # a watchdog that snaps any interrupted transition to its
        # final state, the bulk-load flag that keeps history restore
        # instant, and the startup splash (shown in __init__ below).
        self._page_slide = None
        self._page_anim_page = None
        self._page_watchdog = QTimer(self)
        self._page_watchdog.setSingleShot(True)
        self._page_watchdog.timeout.connect(self._snap_page_transition)
        self._chat_bulk_loading = False
        self._splash: SplashIgnition | None = None
        # Phase 3 state (initialised before _build_ui uses any of it)
        self._palette: CommandPalette | None = None
        self._mic_shadow: QGraphicsDropShadowEffect | None = None
        self._chat_has_messages = False
        self._suggest_row: QWidget | None = None
        self._thinking_row = None
        self._thinking_bubble: QFrame | None = None
        self._thinking_dots: ThinkingDots | None = None
        self._thinking_frame = 0
        self._thinking_timer = QTimer(self)
        self._thinking_timer.setInterval(120)
        self._thinking_timer.timeout.connect(self._advance_thinking_dots)
        self._fade_started = False
        self._fade_anim = None
        # Presence pack (v2.1) state — real objects are built in
        # _init_presence() at the end of __init__; None-safe everywhere.
        self.mini_orb: MiniOrb | None = None
        self._routine_scheduler = None
        self._briefing_fired_date: str | None = None
        # Watchers pack (v2.3) state — engine built in _init_watchers();
        # None-safe everywhere.
        self._watcher_engine = None
        self._last_watcher_spoken = 0.0
        # EYES E6 (v5.45): watch-my-screen state — the engine
        # (core/desktop/screen_watch.ScreenWatcher) is built lazily by
        # _apply_watch_state; the mode itself is GUI-owned state
        # on core/desktop/screen_watch's switchboard (OFF by default,
        # session-scoped, auto-off at session end). The 1 s timer
        # drives tick(); the engine throttles polls to its own
        # 2–5 s cadence and rate-limits brain-bound frames.
        self._screen_watcher = None
        self._screen_watch_timer = QTimer(self)
        self._screen_watch_timer.setInterval(1000)
        self._screen_watch_timer.timeout.connect(self._on_screen_watch_tick)
        try:
            from voice_assistant.core.gui_facade import screen_watch as _sw  # Phase 3 D3: moved to core/desktop/

            _sw.subscribe_watch(self._on_watch_control_changed)
        except Exception:  # noqa: BLE001 — watch mode is an extra
            pass
        # NOSE N1 (v5.44): watcher notices held back while the
        # user is in a call — (kind, message) pairs in arrival
        # order, delivered as ONE digest when the call clears.
        self._call_held_notices: list = []
        # Feels-alive pack (v2.5) state — auto-reconnect bookkeeping,
        # the calendar heads-up seen-set (lazy-loaded from
        # data/heads_up_seen.json), and the clear-history two-tap arm.
        self._was_connected = False
        self._intentional_disconnect = False
        self._reconnect_attempts = 0
        self._reconnect_pending = False
        # Fix 4 (2026-11-05): voice-drop record + terminal
        # give-up latch + cross-episode budget (see
        # gui/window_session_status.py and gui/drop_cause.py).
        self._last_drop = None
        self._reconnect_exhausted = False
        self._reconnect_episodes_failed = 0
        self._last_episode_end_at = None
        self._go_away_seen = False
        self._mic_stall_noted = False
        self._last_status_fatal = False
        # R2 (2026-11-06): session-liveness watch state (see
        # gui/window_session_status.py): the outstanding probe
        # (sent_at, None until the first probe), its last ack,
        # and whether a silent death was already declared for
        # this fall. The timer itself is created in
        # _setup_timers (window_services_trust.py).
        self._liveness_probe_sent_at = None
        self._liveness_last_ack = None
        self._silent_death_declared = False
        self._liveness_awaiting_first_status = False
        self._heads_up_seen: set | None = None
        self._history_clear_armed = False
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.timeout.connect(self._attempt_reconnect)
        # She-learns-you pack (v2.6) state — the self-sent echo guard
        # (texts the window itself injects via send_text come back
        # through _on_transcript as "user"; they are NOT utterances
        # and must never be learned from) and the forget-everything
        # two-tap arm for the Memory page.
        self._self_sent_texts: list = []
        self._learned_clear_armed = False

        self.earcons = Earcons(
            self,
            volume=float(qsettings_get("sounds_volume", settings=self.settings)),
            enabled=bool(qsettings_get("sounds_enabled", settings=self.settings)),
        )

        # Premium Wave 2: splash ignition — shown now, while the UI
        # builds behind it; Phase G (S3): it dismisses when the
        # real boot checks resolve (target 1.2 s, hard cap 2.0 s)
        # or on any click/keypress, and it never blocks
        # construction. Skipped entirely if the app has no GUI
        # focus to give it (defensive try/except).
        try:
            from .firstrun_g import run_boot_checks as _boot_checks

            try:
                _checks = _boot_checks(
                    settings_get=lambda key: self.settings.value(key),
                    config_obj=config)
            except Exception:  # noqa: BLE001 — splash without checks
                _checks = None
            self._splash = SplashIgnition(
                reduced_motion=self._motion_reduced())
            self._splash.show_ignition(checks=_checks)
        except Exception:  # noqa: BLE001
            self._splash = None

        self._build_ui()
        try:
            enable_touch_scrolling(self)
        except Exception:
            pass
        # Feels-alive pack (v2.5): yesterday's conversation is back on
        # screen before anything new can arrive.
        self._restore_chat_history()
        # Phase 3: Ctrl+K opens the command palette from anywhere.
        try:
            self._palette_shortcut = QShortcut(
                QKeySequence("Ctrl+K"), self)
            self._palette_shortcut.activated.connect(
                self._show_command_palette)
        except Exception:  # noqa: BLE001
            self._palette_shortcut = None
        # v5.57 (redo, A9.2): "?" opens the shortcuts sheet — via
        # an application event filter, not a QShortcut, so typing
        # "?" in the composer or any text box still types it (the
        # filter only fires when focus is not a text input; see
        # ChatMixin.eventFilter).
        try:
            _app = QApplication.instance()
            if _app is not None:
                _app.installEventFilter(self)
        except Exception:  # noqa: BLE001
            pass
        self._setup_tray()
        self._setup_timers()
        self._start_background_services()
        self._apply_saved_settings()
        self._init_presence()
        # v3.2: first-run provisioning starts at launch, not at first
        # Connect — and the setup banner explains it while it lands.
        self._maybe_auto_provision()
        self._refresh_setup_banner()

        try:
            geo = qsettings_get("geometry", settings=self.settings)
            if isinstance(geo, (QByteArray, bytes, bytearray)) \
                    and 0 < len(geo) <= 65536:
                self.restoreGeometry(geo)
                self._clamp_to_visible_screen()
        except Exception:
            pass

        try:
            _set_active = getattr(
                audio_manager, "set_mic_consumer_active", None)
            if callable(_set_active):
                _set_active(False)
            audio_manager.start()
        except Exception as e:  # noqa: BLE001
            print(f"[Audio Hardware Error]: {e}")

        # v5.53 (F1): first paint tells the truth about the ear —
        # the wake word ships off, so the idle line opens as the
        # not-listening notice instead of a Ready line that
        # invites talking at a switched-off wake path. Any later
        # status (auto-connect, Connect) overwrites it through
        # _on_status as usual.
        try:
            self._apply_idle_listening_text()
        except Exception:  # noqa: BLE001 — never break startup
            pass

        if not bool(qsettings_get("onboarded", settings=self.settings)):
            QTimer.singleShot(700, self._run_onboarding)

        # Wave 4e (W-22, D-22): the startup crash check shows the
        # crash dialog when VYUK crashed last time — what happened,
        # what was NOT recorded, and the Send / Continue offer.
        # 900 ms: after the onboarding timer is queued, before the
        # plugin-trust ask. The check itself stays silent while a
        # first run is still ahead (the crash waits for the next
        # launch — the signature stays unacknowledged until told).
        QTimer.singleShot(900, self._run_startup_crash_check)

        # v5.48 (programme item 19b): the deferred plugin-trust ask
        # runs once the window is up and the event loop is turning
        # — never during construction/discovery (see
        # _run_deferred_plugin_trust_asks).
        QTimer.singleShot(1200, self._run_deferred_plugin_trust_asks)

        # B16: the startup recovery check re-reads the
        # ledger's interrupted records after launch and
        # refreshes the Activity offer state — never a
        # dialog, never a navigation, never an auto-run (a
        # restart is not consent to re-run a half-done
        # goal). The offer lives on Activity until the user
        # takes it.
        QTimer.singleShot(1500, self._run_startup_recovery_check)

        # B-R1-4w: the adewaskar boot sequence starts here — one
        # singleShot after first paint, alongside (never instead
        # of) the onboarding / plugin-trust / recovery timers
        # above. The sequence itself is core/desktop/boot_sequence
        # (B-R1-4, parent-verified): a state machine the driver
        # ticks, one stage per tick, never a blocking wait.
        # _start_boot_sequence is idempotent — a second start
        # returns the existing sequence, never a second boot.
        # The onboarding above is untouched: it still fires at
        # 700 ms exactly when the onboarded setting is false,
        # and the boot never reads or writes that setting.
        QTimer.singleShot(100, self._start_boot_sequence)

        # v5.54 (Wave 0, DPI stack rule ⑦): when the window
        # crosses to a screen with a different scale factor
        # (WM_DPICHANGED / QScreen change), re-polish + re-layout
        # so QSS and font-metric caches refresh at the new DPR
        # instead of stranding the old one. Deferred: the
        # QWindow handle exists only once the window is native.
        QTimer.singleShot(0, self._hook_screen_changed)



        # Phase 19 item 11 (D2): the Send-to inbox poll. A second
        # launch (right-click "Send to VYUK" while VYUK is already
        # running) cannot open a second window — it writes the file
        # paths to the inbox and exits, and the running instance
        # picks them up here, every 5 s, as current-file context.
        self._send_to_timer = QTimer(self)
        self._send_to_timer.timeout.connect(self._check_send_to_inbox)
        self._send_to_timer.start(5000)
        QTimer.singleShot(1000, self._check_send_to_inbox)
        self._registry_preload_state = "pending"
        self._registry_preload_error = None
        QTimer.singleShot(0, self._start_registry_preload)

    def _start_registry_preload(self):
        if getattr(self, "_registry_preload_state", None) in (
                "loading", "ready"):
            return
        self._registry_preload_state = "loading"

        def _load():
            try:
                from voice_assistant.core.gui_facade import tools
                tools.get_declarations()
            except Exception as exc:
                self._registry_preload_error = exc
                self._registry_preload_state = "failed"
                print(f"[Tools] registry preload failed: {exc}")
                return
            self._registry_preload_state = "ready"

        threading.Thread(
            target=_load, name="vyuk-registry-preload",
            daemon=True).start()

    # -- Phase 19 item 11: file intake (drag-drop + Send-to inbox) --

    def _clamp_to_visible_screen(self):
        try:
            if self.isMaximized() or self.isFullScreen():
                return
            frame = self.frameGeometry()
            visible = 0
            best_top_gap = None
            for screen in QGuiApplication.screens():
                inter = screen.availableGeometry().intersected(frame)
                area = inter.width() * inter.height()
                if area > 0:
                    visible += area
                    gap = inter.y() - frame.y()
                    if inter.width() >= 200 and (
                            best_top_gap is None or gap < best_top_gap):
                        best_top_gap = gap
            visible = min(visible, frame.width() * frame.height())
            if visible >= 200 * 120 and (best_top_gap or 0) <= 48:
                return
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                return
            avail = screen.availableGeometry()
            width = min(self.width(), avail.width())
            height = min(self.height(), avail.height())
            self.resize(width, height)
            self.move(avail.x() + max(0, (avail.width() - width) // 2),
                      avail.y() + max(0, (avail.height() - height) // 2))
        except Exception:
            pass

    def dragEnterEvent(self, event):  # noqa: N802 - Qt naming
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):  # noqa: N802 - Qt naming
        paths = [url.toLocalFile() for url in
                 event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self._accept_handed_files(paths)

    def _accept_handed_files(self, paths) -> None:
        """Shared intake for drag-drop, Send-to launch, and the
        inbox poll: set the current-file context and acknowledge by
        voice. Never raises; a failed intake is spoken, not silent."""
        try:
            from voice_assistant.core.gui_facade import (
                describe_current_files, set_current_files)
            result = set_current_files(paths)
            message = describe_current_files()
            for refused in result.get("refused", []):
                message += (f" I could not take {refused['path']}: "
                            f"{refused['reason']}.")
        except Exception as exc:  # noqa: BLE001 — intake never breaks UI
            message = f"I couldn't take those files. {plain_error_text(exc)}"
        try:
            from voice_assistant.core.gui_facade import speak_text
            speak_text(message)
        except Exception:  # noqa: BLE001 — a silent drop still sets context
            pass

    def _check_send_to_inbox(self) -> None:
        try:
            from voice_assistant.core.gui_facade import collect_send_to_inbox
            paths = collect_send_to_inbox()
        except Exception:  # noqa: BLE001 — the poll never breaks the UI
            return
        if paths:
            self._accept_handed_files(paths)

    def _hook_screen_changed(self):
        try:
            handle = self.windowHandle()
            if handle is not None:
                handle.screenChanged.connect(self._on_screen_changed)
        except Exception:  # noqa: BLE001 — a display nicety
            pass  # must never break startup
        try:
            app = QGuiApplication.instance()
            if app is not None:
                for signal in (app.screenRemoved, app.screenAdded,
                               app.primaryScreenChanged):
                    signal.connect(
                        lambda *_: QTimer.singleShot(
                            0, self._clamp_to_visible_screen))
        except Exception:
            pass


    def _on_screen_changed(self, screen=None):
        try:
            dpr = screen.devicePixelRatio() if screen is not None \
                else self.devicePixelRatio()
            print(f"[dpi] window moved to a screen at "
                  f"{dpr:.2f}x — re-polishing layout")
        except Exception:  # noqa: BLE001
            pass
        try:
            style = self.style()
            style.unpolish(self)
            style.polish(self)
            self.updateGeometry()
            self.update()
        except Exception:  # noqa: BLE001 — never break the window
            pass

    # ------------------------------------------------------------ chrome
    def _toggle_maximize(self):
        if self.isMaximized():
            self.showNormal()
            # Phase D (D13): restore the 6 px arc radius, not the
            # old 24 px — the painted silhouette is chamfer + 6.
            self.shell.radius = 6
        else:
            self.showMaximized()
            self.shell.radius = 0
        self.shell.update()


    def resizeEvent(self, event):
        # v5.57 (redo): capture the panel width BEFORE super()
        # activates the layout — super()'s layout pass already
        # redistributes the splitter (trace: the store read after
        # super() saw the redistributed 341, not the pre-resize
        # 400), so a post-super() store preserves the wrong
        # width. First store in a burst wins; the guard consumes
        # it, so a burst restores the width from before the
        # burst, not a mid-burst redistribution.
        try:
            if getattr(self, "_chat_splitter", None) is not None \
                    and getattr(self, "_chat_width_before_resize",
                                 None) is None:
                self._chat_width_before_resize = \
                    self.chat_panel.width()
        except Exception:  # noqa: BLE001 — the pin is a nicety
            pass
        super().resizeEvent(event)
        if hasattr(self, "_grip"):
            self._grip.move(self.width() - 26, self.height() - 26)
            self._grip.raise_()
        # P2: the briefing summary (like the greeting and banner)
        # re-elides through the HUD's single debounced pass
        # (_schedule_home_reelide), once the layout has settled.
        # The old shape — a synchronous re-elide against the
        # pre-resize width plus a deferred one — showed the text
        # elide, un-elide, then elide again on every resize.
        try:
            _sched = getattr(self, "_schedule_home_reelide", None)
            if _sched is not None:
                _sched()
            else:
                _reelide = getattr(
                    self, "_reelide_briefing_summary", None)
                if _reelide is not None:
                    _reelide()
        except Exception:  # noqa: BLE001 — cosmetic
            pass
        try:
            QTimer.singleShot(0, self._fix_chat_width)
        except Exception:  # noqa: BLE001 — the pin is a nicety
            pass


    def _apply_dock_narrow_rule(self) -> None:
        """UIS5 (composer narrow rule) + UI rethink Build 1: the dock
        fits the panel at every width, so the composer never clips
        again. Four rules, all driven by the panel width:
        - Screen-share hides below _DOCK_NARROW_WIDTH (420), so the
          composer input keeps a usable width. The action stays
          reachable from the header overflow menu.
        - Dictate collapses to icon-only below _DICTATE_TEXT_WIDTH
          (420): its label is what squeezed the input to "cta" on
          the old 300 px panel. The icon, tooltip and accessible
          name stay, so the action is unchanged — only its width.
        - E-F103: Dictate hides entirely below _DICTATE_HIDE_WIDTH
          (380) — at the 300 px panel floor even the 48 px
          icon-only form leaves the input at its 120 px minimum
          and the shortened placeholder still wraps. Dictation
          stays reachable via Ctrl+D; the mic button stays visible.
        - The dock waveform only takes width when it fits: the
          telemetry tick reads _dock_waveform_allowed (see
          _sync_audio_telemetry) and never shows the ribbon while
          it would crush the input. The threshold is computed from
          the live widths, not hardcoded — input min 120 + send +
          dictate + waveform 104 + mic + screen (when shown) + gaps.
        No-op before the dock exists. Called from _fix_chat_width
        (resizes + first show) and from the splitter-moved handler
        (drags).
        """
        try:
            panel = getattr(self, "chat_panel", None)
            if panel is None:
                return
            panel_w = panel.width()
            # Screen-share hides below _DOCK_NARROW_WIDTH (420).
            screen = getattr(self, "btn_screen", None)
            screen_visible = panel_w >= _DOCK_NARROW_WIDTH
            if screen is not None:
                screen.setVisible(screen_visible)
            # Dictate collapses to icon-only below _DICTATE_TEXT_WIDTH
            # (420). Set the text first — the width measurement below
            # reads the button's sizeHint in its new mode.
            dictate = getattr(self, "_btn_dictate", None)
            if dictate is not None:
                dictate.setText(
                    "Dictate" if panel_w >= _DICTATE_TEXT_WIDTH else "")
                # E-F103: Dictate hides entirely below
                # _DICTATE_HIDE_WIDTH (380) — see the constant above.
                dictate.setVisible(panel_w >= _DICTATE_HIDE_WIDTH)
            # The waveform's fit, from live widths (never isVisible:
            # before first show every widget reads invisible, so the
            # visibility is computed from the panel width instead):
            # input min 120 + send + dictate + mic + screen (when
            # shown) + waveform 104 + one 12 px gap between each
            # pair of visible children.
            fixed = 0
            visible_fixed = 0
            for name in ("btn_send", "_btn_dictate", "btn_mic"):
                w = getattr(self, name, None)
                if w is not None:
                    fixed += w.sizeHint().width()
                    visible_fixed += 1
            if screen is not None and screen_visible:
                fixed += screen.sizeHint().width()
                visible_fixed += 1
            waveform = getattr(self, "waveform", None)
            wave_w = (waveform.sizeHint().width()
                      if waveform is not None else 0)
            gap_count = visible_fixed + 1  # input + waveform add a gap
            self._dock_waveform_allowed = (
                120 + fixed + wave_w + gap_count * 12 <= panel_w)
            if not self._dock_waveform_allowed and waveform is not None:
                waveform.setVisible(False)
        except Exception:  # noqa: BLE001 — the rule is a nicety
            pass


    def _apply_breakpoint_tier(self) -> None:
        """UI breakpoints slice: apply the current width tier's
        floors to the stage and hero. P2: the tiers are the one
        layout table in gui/breakpoints.py (compact < 770,
        narrow < 962, standard < 1152, wide < 1600, ultrawide
        >= 1600) — the frame's old 908/1008 tiers were the second
        competing system and are gone; the frame reads the table
        through stage_floor_for / hero_min_width_for /
        chat_floor_for and the sidebar rail follows RAIL_WIDTH
        (962). The hero floor keeps the orb's floor, the stage
        floor keeps the splitter able to honour the chat floor
        without squeezing the stage below its tier floor.
        No-op before the assistant page exists. Called from
        _fix_chat_width, which runs on every resize and at first
        show, so tier changes track the window width without a
        separate resize hook.

        Wide-chat Windows fix (2026-12-02): when the Home HUD
        has built, the HUD owns the chat pin — its tier sets the
        chat FIXED at its §5 width (620 at 1920). This frame
        version sets the chat minimum to the old 300 floor, which
        un-pins it: a later layout pass can then squeeze the chat
        back to ~300 and hand the missing width to the stage
        (the owner's Windows screenshot: rail 280 / centre 600 /
        right 180 — the wide-chat tier HAD run — but chat ~300
        with a ~327 px void in the stage). So when the HUD owns
        the pin, delegate to the MRO-resolved tier instead of
        applying the old floors. Before the HUD builds (other
        pages / pre-HUD states) the old body still runs.
        """
        _owner = _hud_pin_owner(self)
        if _owner is not None:
            try:
                return getattr(type(self), "_apply_breakpoint_tier")(
                    self)
            except Exception:  # noqa: BLE001 — fall through below
                pass
        try:
            stage = getattr(self, "_stage_widget", None)
            if stage is None:
                return
            width = self.width()
            stage.setMinimumWidth(stage_floor_for(width))
            # Golden-fix D1: the splitter child is the stage scroll
            # area, so it carries the same tier floor — otherwise
            # the splitter could squeeze the scroller below the
            # stage floor and the inner stage would scroll
            # horizontally instead of holding its width.
            scroll = getattr(self, "_stage_scroll", None)
            if scroll is not None:
                scroll.setMinimumWidth(stage_floor_for(width))
            hero = getattr(self, "hero", None)
            if hero is not None:
                hero.setMinimumWidth(hero_min_width_for(width))
            # Batch 5 (render-found at 640 px): the hero's own
            # floor is not the binding one — the OrbVisualizer
            # inside it carries a 320 px minimum, and the stacked
            # layout's minimum is the widest child, so the hero
            # stayed 320 wide in the compact tier: the stage was
            # forced to 320, the orb painted past the stage into
            # the chat dock, and the chat starved to ~244 px so
            # the composer overflowed the window edge. Relax the
            # visualizer to the same tier floor; it paints the
            # orb at whatever width it gets.
            visualizer = getattr(self, "visualizer", None)
            if visualizer is not None:
                visualizer.setMinimumWidth(hero_min_width_for(width))
            # Batch 5 (P21 root cause): the chat floor is tiered
            # too (chat_floor_for: 240 compact, 300 elsewhere) —
            # the pure-logic module always said so, but the panel
            # kept its build-time 300 px hard minimum, so the
            # splitter minimum was 240 + 300 + 12 = 552 and the
            # whole shell minimum 64 + 56 + 552 = 672, 32 px over
            # the 640 window: the content overflowed the right
            # edge even once the layout ran. Relax the panel to
            # the tier floor with the stage; chat_target already
            # clamps the split to the same floor, and the tier
            # restores 300 when the window grows back past 962.
            chat = getattr(self, "chat_panel", None)
            if chat is not None:
                chat.setMinimumWidth(chat_floor_for(width))
            # Batch 5: the sidebar rail follows the rail tier
            # (below RAIL_WIDTH, 962 — the boundary where the
            # sidebar row itself becomes 64 px), not the compact
            # tier; the old 908/770 rail threshold stranded the
            # rail visible while the sidebar row was already 64.
            apply_rail = getattr(self, "_apply_sidebar_compact", None)
            if apply_rail is not None:
                apply_rail(width < RAIL_WIDTH)
        except Exception:  # noqa: BLE001 — floors are a nicety
            pass


    def _fix_chat_width(self, first: bool = False):
        """v5.57 (redo, A9.3): the chat opens at the frozen 400 px
        and keeps its width across window resizes — the width from
        before the resize when one was stored, else a dragged
        width, else the current width (floors still enforced);
        the stage never squeezes below its tier floor, the
        chat never below its tier floor (300 px, 240 compact).
        UI breakpoints slice: the stage floor is tiered (420
        comfort, 320 narrow, 240 compact) via chat_target(); a
        drag down through the 1008 boundary keeps the chat width
        while the stage shrinks continuously (no cliff). No-op
        until the splitter is laid out.
        Programmatic moves are guarded so they never
        mark the width user-set.

        Wide-chat Windows fix (2026-12-02): when the Home HUD
        owns the chat pin (see _hud_pin_owner), delegate to it —
        this old body restores stored / dragged widths and
        clamps the chat to the 300 floor, which un-pins the wide
        chat. Before the HUD builds, the old body still runs.
        """
        if _hud_pin_owner(self) is not None:
            try:
                return getattr(type(self), "_fix_chat_width")(
                    self, first=first)
            except Exception:  # noqa: BLE001 — fall through below
                pass
        split = getattr(self, "_chat_splitter", None)
        if split is None or split.width() < 100:
            return
        self._apply_breakpoint_tier()
        avail = split.width() - split.handleWidth()
        if first:
            target = 400
        else:
            stored = getattr(self, "_chat_width_before_resize", None)
            if stored is not None:
                self._chat_width_before_resize = None
                target = stored
            elif getattr(self, "_chat_width_user_set", False):
                target = getattr(self, "_chat_width_user",
                                 self.chat_panel.width())
            else:
                target = self.chat_panel.width()
        target = chat_target(avail, target, self.width())
        # v5.57 fix (battery: test_v530_batch4 widths): ALWAYS
        # setSizes, even when the target already equals the panel
        # width. The guard often fires before the layout applies
        # the new splitter geometry, so an early-return no-op
        # leaves the panel unanchored and the layout then
        # re-proportions it (408 -> 348 on the 1240 -> 1100
        # resize); an explicit setSizes anchors the panel, and
        # the layout takes the shortfall from the stage instead.
        self._fixing_chat_width = True
        try:
            split.setSizes([avail - target, target])
        finally:
            self._fixing_chat_width = False
        # UIS5: the width just changed — re-apply the composer
        # narrow rule (resizes + first show flow through here).
        self._apply_dock_narrow_rule()
        # UI rethink Build 1 (render fix): the briefing summary
        # elides against the label's width — but at resizeEvent
        # time the label still holds its pre-resize width (207 px
        # on the 1280 -> 1024 resize; the final 143 px only lands
        # once this width pass settles), so a synchronous re-elide
        # keeps the full text and the bar clips mid-word. Defer
        # one more pass to after the layout settles.
        try:
            _reelide = getattr(
                self, "_reelide_briefing_summary", None)
            if _reelide is not None:
                QTimer.singleShot(0, _reelide)
        except Exception:  # noqa: BLE001 — cosmetic
            pass


    def _build_titlebar(self) -> TitleBar:
        bar = TitleBar()
        bar.on_toggle_maximize = self._toggle_maximize
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(14, 0, 6, 0)
        layout.setSpacing(8)
        # P2 (§5.1): the titlebar mark is the orb mark, not a
        # typed "V" — the same mark as the sidebar, at 20 px.
        from .orb_mark import OrbMark

        mark = OrbMark(20)
        name = QLabel(config.assistant_name)
        name.setObjectName("titleBarName")
        layout.addWidget(mark)
        layout.addWidget(name)
        layout.addStretch()

        self.btn_cmd_pill = QPushButton("Search or command\u2026   Ctrl+K")
        self.btn_cmd_pill.setObjectName("cmdPill")
        try:
            self.btn_cmd_pill.setIcon(make_icon("search", TEXT_MUTED, 16))
            self.btn_cmd_pill.setIconSize(QSize(16, 16))
        except Exception:  # noqa: BLE001
            pass
        self.btn_cmd_pill.setToolTip("Open the command palette (Ctrl+K)")
        self.btn_cmd_pill.clicked.connect(self._show_command_palette)
        layout.addWidget(self.btn_cmd_pill)
        layout.addSpacing(6)

        btn_min = QPushButton()
        btn_min.setObjectName("winBtn")
        btn_min.setAccessibleName("Minimize window")
        btn_min.setToolTip("Minimize window")
        btn_min.setFixedSize(36, 26)
        btn_min.setIcon(make_icon("minus", TEXT_MUTED, 16))
        btn_min.clicked.connect(self.showMinimized)
        btn_max = QPushButton()
        btn_max.setObjectName("winBtn")
        btn_max.setAccessibleName("Maximize window")
        btn_max.setToolTip("Maximize window")
        btn_max.setFixedSize(36, 26)
        btn_max.setIcon(make_icon("square", TEXT_MUTED, 16))
        btn_max.clicked.connect(self._toggle_maximize)
        btn_close = QPushButton()
        btn_close.setObjectName("winBtn")
        btn_close.setAccessibleName("Close window and quit VYUK")
        btn_close.setToolTip("Close window - quits VYUK")
        btn_close.setFixedSize(36, 26)
        btn_close.setIcon(make_icon("x", TEXT_MUTED, 16))
        btn_close.setStyleSheet(f"QPushButton:hover {{ background-color: {with_alpha(DANGER, 160)}; }}")
        btn_close.clicked.connect(self.close)
        # Stored for the main-window Tab chain (see
        # _apply_main_tab_order) — they are locals otherwise.
        self.btn_win_min = btn_min
        self.btn_win_max = btn_max
        self.btn_win_close = btn_close
        layout.addWidget(btn_min)
        layout.addWidget(btn_max)
        layout.addWidget(btn_close)
        return bar
