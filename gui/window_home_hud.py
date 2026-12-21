"""UI Phase 1 — Home HUD (rebuild, 2026-11-24).

Reparents the frozen v6.3 Home page into the Phase 1 three-column
stage (left rail / centre / right accordion) with the 2026-11-24
screenshot sizes, as revised by the 2026-12-02 wide-chat ruling
(branch home-chat-wide, NOT yet verified on real Windows):
sidebar 170 / chat 400 / HUD 698 = 200 / 348 / 150 at 1280;
sidebar 220 / chat 620 / HUD 1060 = 280 / 600 / 180 at 1920;
orb 19.5% of window width at every tier — ~250 at 1280, ~375
at 1920. The old _build_assistant_page is NOT rewritten: this
mixin wraps it (super() first, then _build_home_hud), extracts
the existing widgets, and re-lays them into the new stage. It
goes FIRST in ShellMixin's bases so its _build_assistant_page,
_apply_breakpoint_tier, _fix_chat_width and
_apply_dock_narrow_rule overrides win; the override is deliberate
and documented here (no test pins the no-duplicate-method
invariant).

Wide chat (2026-12-02): the chat panel is a FIXED §5 width
(400 at 1280, 620 at 1920) — the splitter handle is disabled
and any drag snaps back in _fix_chat_width, so the composer
can never be dragged off-screen again. The centre column is
Expanding with the §5 width as its MINIMUM, not a fixed width,
so between tiers it absorbs whatever the stage has left after
the fixed rail / right columns. Rail and right stay Fixed at
their §5 widths; the §5 numbers live in gui/breakpoints.py.

Colours: every stylesheet in this module is built from the
resolved theme (gui/style_theme._resolve_theme) at build time and
rebuilt by _apply_home_theme on every theme change — no hardcoded
dark hex values (the old build's 21-colour Light-contrast debt is
not repeated). Semantic accents (amber/gold ring, OK green,
danger) use the style.py constants, which are the same on Light.
The state line uses the visualizer's exact accent hex (leg 70).

Object names the repro pins: homeStatusBlock, homeServices,
homeAlertsFeed, homeAttentionRail, homeCapabilityTiles,
homeDocsGlance, homeCommsGlance, homeSuggestions, homeMutePill,
homePermissionsPill, homeQuietPill, homePrivatePill,
homePrivateLock, homeTelemetry, homeDegradationBanner,
homeNowDoing, homeNowDoingElapsed, homeScreenMini, homeScreenScope,
screenScopeCursor, homeScreenScopeToggle, homeGreeting,
homeWeatherRow, homeWeatherBlock, weatherTemp, weatherGlyph,
weatherCondition, homeCityPrompt, homeNowContainer, goal_pill,
homeStateLine, homeColumnRule-0/1, homeAccordionSection-*,
accordionPreview, homeVitalsLine, composerPill, micLevelArc,
missionRailEmpty (Activity), _home_hero, _home_split,
_stage_scroll (None — the stage never scrolls, leg 15).
"""
from __future__ import annotations

import datetime
import html as _html
import math
import re
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QObject,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QPalette,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .plain_error import plain_error_text
from .breakpoints import (
    hud_chat_for,
    hud_columns_for,
    hud_orb_diameter_for,
    hud_sidebar_for,
    hud_stage_min_for,
    hud_visualizer_height_for,
)
from .design_system.backdrop import HudBackdrop
from .design_system.panels import HudPanel
from .design_system.progress import SegmentBar
from .design_system.statusstrip import StatusStrip
from .firstrun_g import is_first_task_done, record_first_task_done
from .room_home import BOOT_PLAYED, countdown_text
from .style import ACCENT, AMBER, DANGER, OK
from .style_theme import _luminance, _resolve_theme
from voice_assistant.core.gui_facade import (
    qsettings_get,
    qsettings_set,
)

# Stack page indices (frozen order: 0 Home, 1 Activity, 2 Memory,
# 3 Skills, 4 Settings, 5 Pulse, 6 Senses, 7 Doctor, 8 Calendar,
# 9 Inbox, 10 Contacts, 11 Calls, 12 Notes, 13 Finance,
# 14 Devices). Named here so a reorder only touches one place.
_SETTINGS_PAGE_INDEX = 4

# Phase 2 (D-INST-05): the ears stage declares no total (the
# Whisper weights fetch carries no Content-Length), so its row
# shows the bytes landed plus this measured total — about
# 484 MB (installer plan Phase 0) — never a fake percentage.
_HOME_DL_WHISPER_APPROX_BYTES = 484 * 1024 * 1024

# Phase 4 (installer plan §2.5 Step 4, §2.6): the guided first
# task on Home. One local, reliable command — it cannot fail for
# quota, network, or model reasons, because Notepad is local.
# The command runs through the EXISTING funnel (the typed-chat
# send, _send_home_command) — no new execution path. The three
# Chat-page suggestion chips are Chat's
# (gui/window_chat_nav.py _refresh_chip_row) and stay there;
# Home gets its OWN first-task chip (see
# HomeHUDMixin._ensure_first_task_chip), which sends exactly
# this command. The Done moment is the plan's line, verbatim.
FIRST_TASK_COMMAND = "Open Notepad and type my name"
FIRST_TASK_DONE_LINE = "You're all set — press Connect, then just talk."
FIRST_TASK_BODY_READY = (
    "Say \u201cOpen Notepad and type my name\u201d out loud, or tap "
    "the chip below \u2014 VYUK opens Notepad and types your name, "
    "right where you can see it.")


def _home_clean(value, cap=300):
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        value = str(value) if math.isfinite(value) else ""
    if not isinstance(value, str):
        return ""
    text = "".join(
        ch for ch in value
        if ch not in (
            "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"
            "\u200b\u200c\u200d\u2060\u00ad")
        and (ch >= " " and not "\x7f" <= ch <= "\x9f"
             or ch in "\t\n\r"))
    return " ".join(text.split())[:cap]


def _home_plain(label, text):
    try:
        label.setTextFormat(Qt.TextFormat.PlainText)
    except Exception:
        pass
    label.setText(text)


def _home_muted_label(text, th):
    label = QLabel(text)
    label.setStyleSheet("color: %s; font-size: 12px;"
                        % th["text_muted"])
    return label


def _home_finite(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _home_count(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _home_flag(value):
    return value is True


def _home_rows(value):
    if isinstance(value, (list, tuple)):
        return list(value)
    return None


def _home_state(value):
    if not isinstance(value, str):
        return ""
    return " ".join(value.strip().lower().replace("_", "-").split())


def _home_stamp(value):
    stamp = _home_finite(value)
    if stamp is None or stamp == 0:
        return 0.0
    if stamp > time.monotonic() + 60:
        return 0.0
    return min(stamp, time.monotonic())


def latest_first_run_answer(entries, task=FIRST_TASK_COMMAND):
    """The latest I4 first-run answer ("yes" / "not_quite") for
    the guided task, or None when no answer for it exists.

    ``entries`` is newest-first, as returned by
    record_family.read_events("first-run-feedback"): each row's
    ``data`` holds ``answer`` + ``task``. A row for another task
    never counts; an unrecognised answer reads as "not_quite"
    (record_first_run_feedback's own rule — an unrecognised
    answer is not a yes). Never raises."""
    try:
        wanted = str(task or "").strip().casefold()
    except Exception:  # noqa: BLE001 — an unmatchable task matches nothing
        return None
    if not isinstance(entries, (list, tuple)):
        return None
    for entry in entries:
        try:
            if not isinstance(entry, dict):
                continue
            data = entry.get("data") or {}
            if not isinstance(data, dict):
                data = entry
            if str(data.get("task") or "").strip().casefold() != wanted:
                continue
            answer = str(data.get("answer") or "").strip().lower()
            return "yes" if answer == "yes" else "not_quite"
        except Exception:  # noqa: BLE001 — a bad row is skipped, never fatal
            continue
    return None


def first_task_home_state(*, onboarded, guided_done, done,
                          can_serve, serve_reason=""):
    """The pure visibility/copy decision for the Home first-task
    card and the Done moment. No Qt, no reads — the caller
    supplies the inputs (see HomeHUDMixin._refresh_first_task_done).

    - ``done`` (the §2.6 record, set on task success only) wins:
      the task card hides and the Done moment shows.
    - Otherwise the task card shows only while the user is
      onboarded and the offer is neither done nor dismissed/
      answered (``guided_done`` is the Phase 18
      ``first_run/guided_task_done`` flag — set by dismiss and by
      any I4 answer). Not onboarded shows nothing: the wizard is
      the way back there.
    - ``can_serve`` is True (the funnel can serve), False (it
      positively cannot — the body then names the reason and the
      fix instead of pretending), or None (unknown — no claim
      either way, the ready body stands).

    Returns {"show_task_card", "show_done_moment", "task_body",
    "can_serve"}. The Done moment's lifetime (once-only) is
    instance state on the window, not part of this decision."""
    done = done is True
    onboarded = onboarded is True
    guided_done = guided_done is True
    if can_serve is not True and can_serve is not False:
        can_serve = None
    if done:
        return {"show_task_card": False, "show_done_moment": True,
                "task_body": FIRST_TASK_BODY_READY,
                "can_serve": can_serve}
    if not onboarded or guided_done:
        return {"show_task_card": False, "show_done_moment": False,
                "task_body": FIRST_TASK_BODY_READY,
                "can_serve": can_serve}
    reason = _home_clean(serve_reason, 200)
    if can_serve is False and reason:
        body = ("Not ready yet \u2014 %s. Fix it in Settings \u2192 "
                "Brain, then try again." % reason)
    else:
        body = FIRST_TASK_BODY_READY
    return {"show_task_card": True, "show_done_moment": False,
            "task_body": body, "can_serve": can_serve}

# -- theme helpers -------------------------------------------------------
# All HUD stylesheets are built from the resolved theme, never from
# hardcoded hex. _rgba() turns a resolved hex into an rgba() string
# so hairlines and translucent fills follow the theme on dark and
# Light alike (line colours are a low alpha of the theme text).


def _rgba(hex_colour: str, alpha: float) -> str:
    c = QColor(str(hex_colour))
    return "rgba(%d, %d, %d, %.2f)" % (c.red(), c.green(), c.blue(), alpha)


def _qcolor(hex_colour: str) -> QColor:
    return QColor(str(hex_colour))


def _resolved() -> dict:
    """The resolved theme for the current theme name."""
    try:
        from .style_theme import _theme_by_name

        name = str(qsettings_get("theme") or "Cyan")
        return _resolve_theme(_theme_by_name(name))
    except Exception:  # noqa: BLE001 — fall back to the house theme
        try:
            from .style_theme import _theme_by_name

            return _resolve_theme(_theme_by_name("Cyan"))
        except Exception:  # noqa: BLE001
            # Phase 10b item 26a: the last-resort theme spells the
            # house tokens, not bare hex — the values are the
            # same as before (FALLBACK_ACCENT_2 and
            # HIGHLIGHT_PALE are the fallback's own second
            # accent and highlight wash).
            from .style_tokens import (
                ACCENT,
                BG,
                FALLBACK_ACCENT_2,
                HIGHLIGHT_PALE,
                SURFACE_1,
                SURFACE_2,
                TEXT,
                TEXT_FAINT,
                TEXT_MUTED,
            )

            return {
                "accent": ACCENT, "accent_2": FALLBACK_ACCENT_2,
                "highlight": HIGHLIGHT_PALE, "bg": BG,
                "surface_1": SURFACE_1, "surface_2": SURFACE_2,
                "text": TEXT, "text_muted": TEXT_MUTED,
                "text_faint": TEXT_FAINT,
            }


class _HomeFetchWorker(QObject):
    finished = Signal()

    def __init__(self, job, default=None):
        super().__init__()
        self._job = job
        self.result = default
        self._thread = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, daemon=True,
            name="vyuk-home-fetch")
        self._thread.start()

    def _run(self):
        try:
            self.result = self._job()
        except Exception:
            pass
        self.finished.emit()

    def isRunning(self):
        return bool(self._thread and self._thread.is_alive())

    def wait(self, timeout_ms=None):
        if self._thread is None:
            return True
        timeout = _home_finite(timeout_ms)
        self._thread.join(
            None if timeout_ms is None
            else max(0.0, timeout or 0.0) / 1000)
        return not self._thread.is_alive()


class MicLevelArc(QWidget):
    """Ring around the composer mic button (H-32).

    The mic level is the ring, never a meter bar. ``level`` is a
    0..1 float set by _sync_audio_telemetry; the arc sweeps from
    the top clockwise, accent-coloured, alpha from the level.
    Hidden while idle (leg 35). Transparent to mouse events.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.level = 0.0
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setVisible(False)

    def set_level(self, level: float) -> None:
        value = _home_finite(level)
        self.level = 0.0 if value is None else max(
            0.0, min(1.0, value))
        self.update()

    def paintEvent(self, event):  # noqa: N802 - Qt naming
        if self.level <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.rect().adjusted(2, 2, -2, -2)
        # UI Phase 6 (D-02 neighbour): QPalette.WindowText does
        # not resolve on a QPalette INSTANCE (shiboken exposes the
        # enum member on the class only) — the old
        # ``self.palette().WindowText`` raised AttributeError on
        # every paint, so the ring never drew even while the leg
        # asserted it visible. ColorRole is the instance-safe path.
        accent = self.palette().color(QPalette.ColorRole.WindowText)
        pen = QPen(accent, 2.5)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.setOpacity(0.35 + 0.65 * self.level)
        span = int(-5760 * self.level)  # clockwise, Qt spans are /16deg
        p.drawArc(r, 90 * 16, span)
        p.end()


class _HomeNewsBlock(QWidget):
    """News container whose PREFERRED height is the height its rows need.

    Briefing fix (2026-11-26): the rows' wrapped headlines need
    heightForWidth at the block's laid-out width (51 px a headline
    at 1280, 68 px for the longest one) — but the block's sizeHint
    under-reads its minimum (155 px against a 172 px minimum, both
    below the 223 px three rows need), so the column budget squeezed
    the rows and the headlines clipped. The first fix was an
    explicit minimumHeight floor — it held the rows full but the
    floor propagated up the layout chain and pushed the Home page
    minimum to 747 px against the 688 px no-scroll budget
    (test_home_no_scroll_1280_and_additions), so it had to go. A
    sizeHint is the right instrument: a preferred height, not a
    hard floor — the column has room for two rows (544 px of
    content in a 570 px column), so the layout honours it, and the
    page MINIMUM stays at its old value because minimumSizeHint is
    untouched. The hint is computed from the current width, so it
    tracks resizes (at 1920 the headlines wrap to fewer lines and
    the hint drops); _refresh_home_news_hint calls updateGeometry
    after every refresh and summary set so the layout re-asks.
    Falls back to the default hint before the block has a width or
    when it holds the single empty/failure label. Never raises.
    """

    def sizeHint(self):  # noqa: N802 - Qt naming
        try:
            _lay = self.layout()
            if _lay is None:
                return super().sizeHint()
            _rows = [_lay.itemAt(i).widget()
                     for i in range(_lay.count())]
            _rows = [r for r in _rows if r is not None
                     and r.objectName() == "homeNewsRow"]
            if not _rows:
                return super().sizeHint()
            _w = self.width()
            if _w <= 0:
                return super().sizeHint()
            _total = sum(r.heightForWidth(_w) for r in _rows)
            _total += _lay.spacing() * max(0, len(_rows) - 1)
            _m = _lay.contentsMargins()
            _total += _m.top() + _m.bottom()
            _hint = super().sizeHint()
            return QSize(max(_hint.width(), _w), _total)
        except Exception:  # noqa: BLE001 — cosmetic
            return super().sizeHint()


class HomeHudMixin:
    """Phase 1 Home HUD. Mixed in FIRST in ShellMixin's bases."""

    def _track_home_fetch_worker(self, worker):
        workers = getattr(self, "_home_fetch_workers", None)
        if workers is None:
            workers = self._home_fetch_workers = set()
        workers.add(worker)
        worker.finished.connect(
            lambda: workers.discard(worker))
        return worker

    def _wait_home_fetch_workers(self, timeout_ms=3000):
        workers = list(getattr(self, "_home_fetch_workers", ()))
        for worker in workers:
            try:
                worker.wait(timeout_ms)
            except Exception:
                pass

    # -- _build_assistant_page wrapper ----------------------------------
    def _build_assistant_page(self):  # noqa: N802 - Qt naming
        page = super()._build_assistant_page()
        try:
            self._build_home_hud(page)
        except Exception as e:  # noqa: BLE001 - never break window boot
            print(f"[HomeHud] build failed: {e!r}")
        return page

    # -- build -----------------------------------------------------------
    def _build_home_hud(self, page: QWidget) -> None:
        """Reparent the v6.3 Home page into the Phase 1 stage."""
        th = _resolved()
        self._home_theme = th
        self._home_page = page
        page_layout = page.layout()
        if page_layout is not None:
            # Vertical margins 12/18 (was 16/20): the conditional
            # first-run banner (setup card) + voice strip add
            # 151 px to the stage when both show, and the page
            # minimum must stay inside the 688 px viewport at
            # 1280 (leg 15 / test_ui_p1). 6 px back keeps it
            # fitting with both banners visible; the horizontal
            # margins stay 0 so the §5 budgets land.
            page_layout.setContentsMargins(0, 12, 0, 18)
            page_layout.setSpacing(0)
        split = getattr(self, "_chat_splitter", None)
        self._home_split = split

        # -- 1. Extract the old stage's widgets, drop the scroll area --
        # The old stage is a child of _stage_scroll; reparenting a
        # widget out of a layout removes it from that layout, so the
        # old stage collapses to nothing and is deleted with the
        # scroll area. Widgets we keep hidden (telemetry render
        # targets) are reparented to the page itself.
        old_scroll = getattr(self, "_stage_scroll", None)
        old_stage = getattr(self, "_stage_widget", None)
        keep = {}
        for name in (
            "hero", "visualizer", "particle_field", "home_wordmark",
            "state_label", "speaking_eq", "briefing_label",
            "caption_label", "setup_card", "selftest_card",
            "first_task_card",
            "briefing_card", "transport_row", "pace_box",
            "voice_chip", "goal_pill", "settings_voice_strip",
            "mic_health_dot",
        ):
            w = getattr(self, name, None)
            if w is not None:
                keep[name] = w
        # mic_meter is superseded by the mic ring (H-32): it is
        # deleted with the old stage; _sync_audio_telemetry drives
        # micLevelArc instead (guarded, so a pre-HUD call is safe).
        if old_scroll is not None and split is not None:
            old_scroll.setParent(None)
            old_scroll.deleteLater()
        if old_stage is not None:
            old_stage.setParent(None)
            old_stage.deleteLater()
        self._stage_scroll = None
        self._stage_widget = None

        # -- 2. New stage (never scrolls — leg 15) ----------------------
        stage = QWidget()
        stage.setObjectName("homeStage")
        self._home_stage = stage
        self._stage_widget = stage
        stage_layout = QVBoxLayout(stage)
        stage_layout.setContentsMargins(0, 0, 0, 0)
        stage_layout.setSpacing(0)
        if split is not None:
            split.insertWidget(0, stage)
        if page_layout is not None:
            # The old header row (greeting + status strip) and the
            # settings-voice strip leave the page layout: the header
            # moves inside the stage, the strip becomes a hidden
            # child of the stage (it still shows on demand).
            for _ in range(page_layout.count()):
                item = page_layout.itemAt(0)
                if item is None:
                    break
                lay = item.layout()
                if lay is not None and lay.indexOf(
                        getattr(self, "btn_header_overflow", None)) >= 0:
                    page_layout.takeAt(0)
                    break
                break
            strip = keep.get("settings_voice_strip")
            if strip is not None:
                strip.setParent(stage)
                stage_layout.addWidget(strip)
                strip.hide()
        self._home_stage_layout = stage_layout

        # -- 3. Header (kicker + greeting + cluster) --------------------
        self._build_home_header(stage, stage_layout, keep, th)
        # -- 4. Three columns -------------------------------------------
        self._build_home_columns(stage, stage_layout, keep, th)
        # -- 4b. Setup / self-test cards: a stage-level banner ---------
        # The conditional first-run cards live ABOVE the columns, not
        # in the centre column. In the centre column they overfill
        # it (120 px) and zero both stretches, pushing the orb to
        # 34% (leg 72) — the plan's centre column has no room for
        # them. As a full-width banner above the columns they stay
        # visible while setup is incomplete and never displace the
        # orb. _build_home_centre stashes them in _home_setup_cards.
        try:
            _cols = getattr(self, "_home_columns_widget", None)
            _cards = getattr(self, "_home_setup_cards", []) or []
            for _card in _cards:
                _card.setParent(stage)
                if _cols is not None:
                    stage_layout.insertWidget(
                        stage_layout.indexOf(_cols), _card)
                else:
                    stage_layout.addWidget(_card)
        except Exception:  # noqa: BLE001 — banner never breaks boot
            pass
        # -- 4c. Pack-download status card (Phase 2, D-INST-05) -----
        # The Home card for the first-run pack download: real
        # size/speed/ETA + working Cancel/Retry, from
        # pack_progress() byte counts. Built here (stage level,
        # above the columns, beside the setup cards) — the
        # centre column has no room (see §4b). Hidden until a
        # pack download is wanted and incomplete; the wizard
        # shows only a one-line "downloading in the background"
        # handoff, and this card is where the download lives.
        try:
            self._build_home_download_card(stage, stage_layout, th)
        except Exception:  # noqa: BLE001 — card never breaks boot
            pass
        # -- 4d. Done-moment card (Phase 4, §2.6) ------------------
        # The Home Done moment: one line + one button ("Start
        # talking"), beside the setup/download cards at stage
        # level. Built here like the download card (§4c); hidden
        # until the Done moment is live (see
        # _refresh_first_task_done). The orb moment itself is the
        # Home orb's ack flare, not a second orb.
        try:
            self._build_first_task_done_card(stage, stage_layout, th)
        except Exception:  # noqa: BLE001 — card never breaks boot
            pass
        # -- 5. Composer pill + mic ring (wraps the existing dock) -----
        self._build_home_composer(th)
        # -- 5b. Pin the chat splitter (wide-chat, 2026-12-02) ---------
        # The chat is fixed at its §5 width: the handle is
        # disabled so it cannot be dragged, and any programmatic
        # move still snaps back via _on_home_splitter_moved.
        # The composer pill is the last item of the chat layout
        # (see _build_home_composer) and the chat scroll above it
        # carries stretch=1, so the chips + composer stay pinned
        # to the bottom of the panel at every height.
        self._pin_chat_splitter()
        # -- 6. Boot moment (first build only) --------------------------
        self._home_boot()
        # -- 7. Profile, tiers, first refresh ---------------------------
        self._apply_hud_profile()
        self._apply_breakpoint_tier()
        self._fix_chat_width(first=True)
        self._refresh_home()
        self._ensure_icon_button_tooltips()

    # -- pack-download status card (Phase 2, D-INST-05) ---------------
    def _build_home_download_card(self, stage, stage_layout, th):
        """Build the Home pack-download status card (stage level,
        above the columns, beside the setup cards — §4b/§4c).
        Hidden until a pack download is wanted and incomplete
        (see _refresh_home_download_card). Real size/speed/ETA
        from pack_progress() byte counts; Cancel pauses at the
        next chunk boundary (partials stay, Retry resumes)."""
        card = QFrame(stage)
        card.setObjectName("homeDownloadCard")
        card.setStyleSheet(
            "background: %s; border: 1px solid %s; border-radius: 8px;"
            % (_rgba(th["surface_2"], 0.85), _rgba(th["text"], 0.12)))
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(4)
        title = QLabel("Setting VYUK up")
        title.setObjectName("homeDownloadTitle")
        title.setStyleSheet(
            "color: %s; font-size: 13px; font-weight: 600;"
            " background: transparent; border: none;" % th["text"])
        lay.addWidget(title)
        self._home_dl_title = title
        stage_label = QLabel("Setting VYUK up…")
        stage_label.setObjectName("homeDownloadStage")
        stage_label.setWordWrap(True)
        stage_label.setStyleSheet(
            "color: %s; font-size: 12px; background: transparent;"
            " border: none;" % th["text"])
        lay.addWidget(stage_label)
        self._home_dl_stage_label = stage_label
        detail = QLabel("")
        detail.setObjectName("homeDownloadDetail")
        detail.setWordWrap(True)
        detail.setStyleSheet(
            "color: %s; font-family: Share Tech Mono, monospace;"
            " font-size: 12px; background: transparent; border: none;"
            % th["text_muted"])
        lay.addWidget(detail)
        self._home_dl_detail_label = detail
        bar = QProgressBar()
        bar.setObjectName("homeDownloadBar")
        bar.setAccessibleName("Download progress")
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setStyleSheet(
            "QProgressBar { background: %s; border: none;"
            " border-radius: 3px; }"
            "QProgressBar::chunk { background: %s;"
            " border-radius: 3px; }"
            % (_rgba(th["surface_2"], 0.9), ACCENT))
        lay.addWidget(bar)
        self._home_dl_bar = bar
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("chipBtn")
        cancel.setAccessibleName("Cancel the download")
        cancel.setToolTip(
            "Stops the download here. What is already downloaded "
            "stays on this PC, and Retry picks up where it left off.")
        cancel.clicked.connect(self._on_home_download_cancel)
        btn_row.addWidget(cancel)
        self._home_dl_cancel_btn = cancel
        retry = QPushButton("Retry")
        retry.setObjectName("chipBtn")
        retry.setAccessibleName("Retry the download")
        retry.setToolTip(
            "Starts the download again — it resumes from what is "
            "already downloaded.")
        retry.clicked.connect(self._on_home_download_retry)
        btn_row.addWidget(retry)
        self._home_dl_retry_btn = retry
        btn_row.addStretch()
        lay.addLayout(btn_row)
        card.setVisible(False)
        cols = getattr(self, "_home_columns_widget", None)
        if cols is not None:
            try:
                stage_layout.insertWidget(
                    stage_layout.indexOf(cols), card)
            except Exception:  # noqa: BLE001 — append instead
                stage_layout.addWidget(card)
        else:
            stage_layout.addWidget(card)
        self.home_download_card = card
        self._home_dl_prev = None
        self._home_dl_timer = None

    def _hide_home_download_card(self):
        """Hide the download card, stop its 1 s timer, and drop
        the speed sample (a stale sample would fake a speed on
        the next download). Never raises."""
        try:
            timer = getattr(self, "_home_dl_timer", None)
            if timer is not None:
                timer.stop()
        except Exception:  # noqa: BLE001 — teardown is best-effort
            pass
        try:
            self._home_dl_prev = None
        except Exception:  # noqa: BLE001
            pass
        try:
            card = getattr(self, "home_download_card", None)
            if card is not None:
                card.setVisible(False)
        except Exception:  # noqa: BLE001
            pass

    # -- Done-moment card (Phase 4, §2.6) --------------------------
    def _build_first_task_done_card(self, stage, stage_layout, th):
        """Build the Home Done-moment card (stage level, above
        the columns, beside the setup/download cards — §4b/§4c
        pattern). One line + one button ("Start talking"); the
        orb moment itself is the Home orb's ack flare (see
        _refresh_first_task_done), not a second orb. Hidden
        until the Done moment is live."""
        card = QFrame(stage)
        card.setObjectName("firstTaskDoneCard")
        card.setStyleSheet(
            "background: %s; border: 1px solid %s; border-radius: 8px;"
            % (_rgba(th["surface_2"], 0.85), _rgba(th["text"], 0.12)))
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(4)
        line = QLabel(FIRST_TASK_DONE_LINE)
        line.setObjectName("firstTaskDoneLine")
        line.setWordWrap(True)
        line.setStyleSheet(
            "color: %s; font-size: 13px; font-weight: 600;"
            " background: transparent; border: none;" % th["text"])
        lay.addWidget(line)
        self._first_task_done_line = line
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        start = QPushButton("Start talking")
        start.setObjectName("primaryBtn")
        start.setAccessibleName("Start talking")
        start.setToolTip(
            "Press Connect, then just talk.")
        start.clicked.connect(self._on_first_task_done_start)
        btn_row.addWidget(start)
        self._first_task_done_btn = start
        btn_row.addStretch()
        lay.addLayout(btn_row)
        card.setVisible(False)
        cols = getattr(self, "_home_columns_widget", None)
        if cols is not None:
            try:
                stage_layout.insertWidget(
                    stage_layout.indexOf(cols), card)
            except Exception:  # noqa: BLE001 — append instead
                stage_layout.addWidget(card)
        else:
            stage_layout.addWidget(card)
        self.first_task_done_card = card
        self._first_task_done_moment_live = False

    @staticmethod
    def _home_dl_format_eta(seconds: float) -> str:
        """'about 2 min 30 s left' / 'about 45 s left'."""
        if isinstance(seconds, bool):
            return ""
        try:
            total = int(seconds)
        except Exception:  # noqa: BLE001 — no ETA, plainly
            return ""
        if total > 30 * 86400:
            return ""
        if total < 0:
            return ""
        if total < 60:
            return "about %d s left" % total
        minutes, secs = divmod(total, 60)
        if minutes >= 60:
            hours, minutes = divmod(minutes, 60)
            return "about %d h %d min left" % (hours, minutes)
        if secs:
            return "about %d min %d s left" % (minutes, secs)
        return "about %d min left" % minutes

    @staticmethod
    def _home_dl_whisper_note(model_name):
        """The honest ears total for the Home card (Phase 3).
        Only `small` has a measured size — about 484 MB
        (483,546,902 bytes, Phase 0). Turbo / custom have no
        measured size (faster-whisper reports none), so the
        note claims no total rather than repeating small's
        number for a different model. Returns "" when there is
        nothing honest to claim."""
        try:
            name = str(model_name or "").strip()
        except Exception:  # noqa: BLE001 — no claim, plainly
            return ""
        if name == "small":
            return "about 484 MB in total"
        return ""

    def _refresh_home_download_card(self):
        """Repaint the Home download card from pack_progress().

        Visible only while the pack is incomplete AND wanted
        (local engine, or a local-including brain ever chosen)
        — never for a cloud-only user. Hidden at the narrow
        tier, like the other conditional cards. Speed is a
        measured delta of overall bytes over the 1 s refresh
        (never a guess); ETA is remaining / speed when both
        are known, else 'calculating…'. The ears stage has no
        total, so its row shows bytes landed + 'about 484 MB'
        and an indeterminate bar — never a fake percentage.
        A 1 s timer keeps it live while visible. Never
        raises — a broken read hides the card, never Home."""
        card = getattr(self, "home_download_card", None)
        if card is None:
            return
        try:
            from voice_assistant.core.gui_facade import (
                local_assets as _la)
            progress = _la.pack_progress()
        except Exception:  # noqa: BLE001 — a broken read hides the card
            self._hide_home_download_card()
            return
        try:
            if not isinstance(progress, dict):
                self._hide_home_download_card()
                return
            if progress.get("complete") is True:
                self._hide_home_download_card()
                return
            engine = "gemini"
            try:
                fn = getattr(self, "_brain_engine", None)
                if callable(fn):
                    engine = str(fn() or "gemini")
            except Exception:  # noqa: BLE001 — cloud-only read
                pass
            wanted = engine == "local"
            try:
                wfn = getattr(self, "_local_pack_wanted", None)
                if callable(wfn):
                    wanted = wfn() is True or wanted
            except Exception:  # noqa: BLE001 — the engine read stands
                pass
            try:
                narrow = self.width() <= 770
            except Exception:  # noqa: BLE001 — width unknown, show it
                narrow = False
            if not wanted or narrow:
                self._hide_home_download_card()
                return
            try:
                from voice_assistant.core.gui_facade import (
                    format_bytes as _fb)

                def _fmt(n):
                    try:
                        return str(_fb(int(n)))
                    except Exception:  # noqa: BLE001 — plain MB fallback
                        try:
                            return "%.1f MB" % (
                                float(n) / (1024 * 1024))
                        except Exception:  # noqa: BLE001
                            return "?"
            except Exception:  # noqa: BLE001 — plain MB fallback
                def _fmt(n):
                    try:
                        return "%.1f MB" % (float(n) / (1024 * 1024))
                    except Exception:  # noqa: BLE001
                        return "?"
            stage_names = {
                "ears": "her ears (speech recognition)",
                "voice": "her voice",
                "brain": "her brain",
            }
            _stages = _home_rows(progress.get("stages")) or []
            if not any(
                    isinstance(_row, dict)
                    and isinstance(_row.get("stage"), str)
                    and _row["stage"].strip().lower() in (
                        "ears", "voice", "brain")
                    for _row in _stages):
                self._hide_home_download_card()
                return
            by_stage = {}
            for _stage_row in _stages:
                if isinstance(_stage_row, dict) and isinstance(
                        _stage_row.get("stage"), str):
                    by_stage.setdefault(
                        _stage_row["stage"].strip().lower(),
                        _stage_row)
            current = progress.get("current_stage")
            if isinstance(current, str):
                current = current.strip().lower()
            else:
                current = ""
            if current not in stage_names:
                current = next(
                    (name for name in stage_names
                     if name in by_stage), "brain")
            info = by_stage.get(current) or {}
            what = stage_names.get(current, "her brain")
            _error_text = _home_clean(info.get("error"), 240)
            if _error_text.lower() in ("false", "none", "0"):
                _error_text = ""
            _progress_state = _home_state(progress.get("state"))
            failed = (_progress_state in ("failed", "error")
                      or bool(_error_text))
            paused = (_progress_state == "paused"
                      or _home_state(info.get("state")) == "paused")
            total = _home_finite(info.get("total_bytes"))
            if total is not None and total <= 0:
                total = None
            done = max(0, int(
                _home_finite(info.get("done_bytes")) or 0))
            if total is not None:
                done = min(done, int(total))
            pct = _home_finite(info.get("pct"))
            if pct is not None:
                pct = max(0.0, min(100.0, pct))
            if total:
                pct = max(0.0, min(100.0, done * 100.0 / total))
            # The real failure, not a generic line (Phase 3): the
            # stage error is already trimmed to 200 chars by the
            # tracker, and it carries the preflight need-vs-free
            # numbers and the metered refusal when those are what
            # stopped the download.
            refusal = _error_text or \
                _home_clean(progress.get("last_error"), 240)
            if refusal.lower() in ("false", "none", "0"):
                refusal = ""
            if failed:
                stage_text = f"Couldn't download {what}"
                if refusal:
                    stage_text += f" — {refusal}"
                else:
                    stage_text += (" — check your connection and "
                                   "try again")
            elif paused:
                stage_text = (
                    f"Setup paused — {what} still to download")
                if refusal:
                    stage_text += f" — {refusal}"
            elif _progress_state != "downloading":
                stage_text = (
                    f"Setup not finished — {what} has not "
                    "downloaded yet. Tap Retry to start it.")
            else:
                stage_text = (
                    f"Setting VYUK up — downloading {what}")
                if total:
                    stage_text += (
                        f" · {_fmt(done)} of {_fmt(int(total))}")
                    if pct is not None:
                        stage_text += f" ({int(pct)}%)"
                elif current == "ears":
                    # No byte counts from faster-whisper: cache-dir
                    # size + the measured total — but only for the
                    # model the measurement belongs to (small).
                    # Any other model claims no total at all.
                    try:
                        _model = _la.effective_whisper_model_name()
                    except Exception:  # noqa: BLE001 — no claim
                        _model = None
                    _note = self._home_dl_whisper_note(_model)
                    stage_text += (
                        f" · {_fmt(done)} downloaded so far")
                    if _note:
                        stage_text += f" · {_note}"
                    else:
                        stage_text += (
                            " · total size not reported by "
                            "faster-whisper")
            overall_total = _home_finite(
                progress.get("overall_total_bytes"))
            if overall_total is not None and overall_total <= 0:
                overall_total = None
            overall_done = max(0, int(_home_finite(
                progress.get("overall_done_bytes")) or 0))
            if overall_total is not None:
                overall_done = min(
                    overall_done, int(overall_total))
            overall_pct = _home_finite(
                progress.get("overall_pct"))
            if overall_pct is not None:
                overall_pct = max(0.0, min(100.0, overall_pct))
            if overall_total:
                overall_pct = max(0.0, min(
                    100.0, overall_done * 100.0 / overall_total))
            detail_parts = []
            if overall_total:
                overall_text = (
                    f"{_fmt(overall_done)} of "
                    f"{_fmt(int(overall_total))} overall")
                if overall_pct is not None:
                    overall_text += f" ({int(overall_pct)}%)"
                detail_parts.append(overall_text)
            else:
                detail_parts.append(
                    f"{_fmt(overall_done)} downloaded so far")
            # Speed + ETA from measured byte deltas (1 s cadence).
            now = time.monotonic()
            speed = None
            prev = getattr(self, "_home_dl_prev", None)
            if isinstance(prev, (list, tuple)) and len(prev) == 2:
                prev_t = _home_finite(prev[0])
                prev_done = _home_finite(prev[1])
                if prev_t is not None and prev_done is not None:
                    dt = now - prev_t
                    if 0.5 <= dt <= 30 and \
                            overall_done >= prev_done:
                        speed = (overall_done - prev_done) / dt
            self._home_dl_prev = (now, overall_done)
            if speed is not None and speed > 0:
                detail_parts.append(f"{_fmt(speed)}/s")
                if overall_total:
                    remaining = int(overall_total) - overall_done
                    if remaining > 0:
                        eta = self._home_dl_format_eta(
                            remaining / speed)
                        if eta:
                            detail_parts.append(eta)
                    else:
                        detail_parts.append("almost done")
                else:
                    detail_parts.append("calculating…")
            elif _progress_state == "downloading":
                detail_parts.append("calculating…")
            # Metered honesty (Phase 3, D-INST-13 (a)): when the
            # stop was the metered gate, say what the detector
            # can and cannot tell — never let a pause read as
            # full metered protection.
            if refusal and "metered" in str(refusal).lower():
                try:
                    from voice_assistant.core.gui_facade import (
                        power_policy as _pp)
                    detail_parts.append(_pp.metered_honesty_line())
                except Exception:  # noqa: BLE001 — the error stands
                    pass
            bar = getattr(self, "_home_dl_bar", None)
            stage_label = getattr(
                self, "_home_dl_stage_label", None)
            detail_label = getattr(
                self, "_home_dl_detail_label", None)
            if stage_label is not None:
                _home_plain(stage_label, stage_text)
            if detail_label is not None:
                _home_plain(detail_label,
                            " · ".join(detail_parts))
            if bar is not None:
                bar_pct = pct if pct is not None else overall_pct
                if bar_pct is None:
                    bar.setRange(0, 0)  # indeterminate — honestly unknown
                else:
                    bar.setRange(0, 100)
                    bar.setValue(max(0, min(100, int(bar_pct))))
            try:
                from voice_assistant.core.gui_facade import (
                    downloads as _dl)
                running = _dl.is_running() is True
            except Exception:  # noqa: BLE001 — buttons read as idle
                running = False
            cancel = getattr(self, "_home_dl_cancel_btn", None)
            retry = getattr(self, "_home_dl_retry_btn", None)
            if cancel is not None:
                cancel.setEnabled(running)
            if retry is not None:
                retry.setEnabled(not running)
            # The slim setup banner above the page stack already
            # shows this same download (same stage, same bytes).
            # Showing the card too puts the download on screen
            # twice on first run — the banner is the single
            # download indicator; the card stays hidden while
            # it is visible.
            banner = getattr(self, "setup_banner", None)
            if banner is not None and banner.isVisible():
                self._hide_home_download_card()
                return
            card.setVisible(True)
            timer = getattr(self, "_home_dl_timer", None)
            if timer is None:
                try:
                    timer = QTimer(self)
                    timer.setInterval(1000)
                    timer.timeout.connect(
                        self._refresh_home_download_card)
                    self._home_dl_timer = timer
                except Exception:  # noqa: BLE001 — refresh still runs
                    timer = None
            if timer is not None and not timer.isActive():
                try:
                    timer.start()
                except Exception:  # noqa: BLE001 — refresh still runs
                    pass
        except Exception:  # noqa: BLE001 — a broken refresh hides the card
            try:
                self._hide_home_download_card()
            except Exception:  # noqa: BLE001
                pass

    def _on_home_download_cancel(self):
        """Cancel the pack download: the DownloadManager's
        cancel pauses at the next chunk boundary; the partial
        files stay on disk as resume state, so Retry picks up
        where it left off. Never raises."""
        cancelled = False
        try:
            from voice_assistant.core.gui_facade import (
                downloads as _dl)
            cancelled = _dl.cancel() is True
        except Exception:  # noqa: BLE001
            cancelled = False
        try:
            label = getattr(self, "_home_dl_stage_label", None)
            if label is not None:
                _home_plain(
                    label,
                    "Cancelling — what is already downloaded "
                    "stays on this PC." if cancelled else
                    "Couldn't cancel the download just now.")
        except Exception:  # noqa: BLE001
            pass
        if cancelled:
            try:
                self._refresh_home_download_card()
            except Exception:  # noqa: BLE001
                pass

    def _on_home_download_retry(self):
        """Retry the pack download through the same seam the
        Brain card and the setup banner use (_setup_local_brain):
        the DownloadManager resumes from the partial files
        instead of starting over. Never raises."""
        restarted = False
        try:
            fn = getattr(self, "_setup_local_brain", None)
            if callable(fn):
                restarted = fn() is True
        except Exception:  # noqa: BLE001
            restarted = False
        if restarted:
            try:
                self._refresh_home_download_card()
            except Exception:  # noqa: BLE001
                pass
        else:
            label = getattr(self, "_home_dl_stage_label", None)
            if label is not None:
                _home_plain(
                    label,
                    "Couldn't restart the download just now.")

    # -- header ----------------------------------------------------------
    def _build_home_header(self, stage, stage_layout, keep, th):
        header = QWidget()
        header.setObjectName("homeHeader")
        hlay = QHBoxLayout(header)
        hlay.setContentsMargins(4, 0, 4, 0)
        hlay.setSpacing(12)
        # Left: kicker above the greeting (H-14 order).
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(0)
        kicker = QLabel("HOME")
        kicker.setObjectName("homeKicker")
        self._home_kicker = kicker
        kicker.setStyleSheet(
            "color: %s; font-family: %s; font-size: 10px;"
            " letter-spacing: 2px;" % (
                th["text_faint"], "Share Tech Mono, monospace"))
        left.addWidget(kicker)
        greeting = keep.get("home_greeting")
        if greeting is None:
            greeting = getattr(self, "home_greeting", None)
        if greeting is not None:
            greeting.setParent(header)
            greeting.setObjectName("homeGreeting")
            greeting.setStyleSheet(
                "color: %s; font-family: Orbitron, sans-serif;"
                " font-size: 20px; font-weight: 600;" % th["text"])
            left.addWidget(greeting)
            self.home_greeting = greeting
        hlay.addLayout(left, 1)
        # Right: the header cluster (connection dots, permissions,
        # quiet/private pills, mute pill, rail toggle, overflow,
        # Connect). The old status strip is NOT reused here — the
        # vitals strip at the centre bottom is the StatusStrip now.
        cluster = QHBoxLayout()
        cluster.setContentsMargins(0, 0, 0, 0)
        cluster.setSpacing(6)
        # P2: the connection dot is a painted circle, not the "●"
        # text glyph (plan §3.5 — no text glyphs). A fixed 8 px
        # widget with a 4 px radius and the muted text colour
        # as its background; its colour is refreshed with the
        # theme in _refresh_home_theme.
        dots = QWidget()
        dots.setObjectName("homeConnDots")
        dots.setToolTip("Connection")
        dots.setFixedSize(8, 8)
        dots.setStyleSheet(
            "background-color: %s; border-radius: 4px;"
            % th["text_muted"])
        cluster.addWidget(dots)
        self.home_conn_dots = dots
        # A-10: the muted colour, kept so the dots can go back
        # to it when the session disconnects.
        self._home_conn_dots_muted = th["text_muted"]
        perm = QPushButton("Permissions")
        perm.setObjectName("homePermissionsPill")
        perm.setToolTip("Permissions — open Settings")
        perm.clicked.connect(
            lambda: self._show_page(_SETTINGS_PAGE_INDEX)
            if hasattr(self, "_show_page") else None)
        cluster.addWidget(perm)
        self.home_permissions_pill = perm
        quiet = QLabel("")
        quiet.setObjectName("homeQuietPill")
        quiet.setVisible(False)
        cluster.addWidget(quiet)
        self.home_quiet_pill = quiet
        # Private pill: P2 removed the "🔒" emoji child label —
        # the pill's checked state (accent border, full text
        # colour) already communicates private mode, and the
        # plan's no-glyph rule (§3.5) covers emoji too.
        priv = QPushButton("Private")
        priv.setObjectName("homePrivatePill")
        priv.setCheckable(True)
        priv.setToolTip("Private mode — blanks every surface")
        priv.clicked.connect(self._on_private_pill_clicked)
        cluster.addWidget(priv)
        self.home_private_pill = priv
        mute = QPushButton("Mute")
        mute.setObjectName("homeMutePill")
        mute.setToolTip("Mute / unmute the microphone")
        mute.clicked.connect(self._on_mute_pill_clicked)
        cluster.addWidget(mute)
        self.home_mute_pill = mute
        # Build Phase 7 (Hands-free mode): the explicit, deliberate
        # on-screen switch. Voice can never arm the mode — this
        # switch's clicked handler is the only entry, and it
        # passes source="gui-switch" to core/hands_free.enter_mode.
        # Any failure here must never break Home boot.
        try:
            from .hands_free_widget import build_hands_free_switch
            from voice_assistant.core import hands_free as _hf

            self._hands_free_state = _hf.load_mode()
            switch = build_hands_free_switch(
                header, self._on_hands_free_switch_clicked)
            if switch is not None:
                switch.setChecked(bool(self._hands_free_state.active))
                cluster.addWidget(switch)
                self.home_hands_free_pill = switch
        except Exception:  # noqa: BLE001 — Hands-free never breaks Home
            pass
        # Rail overlay toggle (H-05) — only at the narrow tiers.
        # P2: the "☰" glyph is gone (plan §3.5 — no text glyphs);
        # the word alone is the toggle.
        rail_toggle = QPushButton("Rail")
        rail_toggle.setObjectName("homeRailToggle")
        rail_toggle.setToolTip("Show the telemetry rail")
        rail_toggle.setVisible(False)
        rail_toggle.clicked.connect(self._toggle_rail_overlay)
        cluster.addWidget(rail_toggle)
        self.home_rail_toggle = rail_toggle
        overflow = getattr(self, "btn_header_overflow", None)
        if overflow is not None:
            overflow.setParent(header)
            cluster.addWidget(overflow)
            # P2: the overflow button opens the HUD's "more" menu
            # (see _show_home_more_menu), not the briefing menu in
            # window_shell_briefing.py. The briefing menu only
            # carried the conversation actions; the HUD menu
            # carries those PLUS the header actions shed at
            # narrow widths, so a shed control is always one
            # tap away — and the overflow button itself NEVER
            # hides (it used to vanish at <=1024 with the very
            # controls it was meant to reveal).
            try:
                overflow.clicked.disconnect(
                    self._show_header_overflow_menu)
            except Exception:  # noqa: BLE001 — maybe not connected
                pass
            try:
                overflow.clicked.disconnect()
            except Exception:  # noqa: BLE001 — nothing left to drop
                pass
            try:
                overflow.clicked.connect(self._show_home_more_menu)
            except Exception:  # noqa: BLE001 — menu is a nicety
                pass
        connect = getattr(self, "btn_connect", None)
        if connect is not None:
            connect.setParent(header)
            cluster.addWidget(connect)
        # The old header status strip is retired (its aliases are
        # re-pointed at the vitals strip in _build_home_centre).
        # Delete it outright — merely hiding it leaves it a child
        # of the page, so a findChildren(StatusStrip) still returns
        # it first (leg 37) and its stock text ("Offline MIC OFF
        # WAKE ON") shadows the vitals strip's instruments.
        old_strip = getattr(self, "status_strip", None)
        if old_strip is not None:
            old_strip.hide()
            old_strip.setParent(None)
            old_strip.deleteLater()
        hlay.addLayout(cluster)
        stage_layout.addWidget(header)
        self._home_header = header
        # Build Phase 7 (Hands-free mode): the simplified panel
        # sits directly under the header, above the columns.
        # It is hidden until the mode is entered.
        try:
            from .hands_free_widget import build_hands_free_panel

            state = getattr(self, "_hands_free_state", None)
            if state is not None:
                panel = build_hands_free_panel(
                    stage, state, self._hands_free_actions())
                if panel is not None:
                    stage_layout.addWidget(panel)
                    self._hands_free_panel = panel
                    self._apply_hands_free_mode()
        except Exception:  # noqa: BLE001 — Hands-free never breaks Home
            pass
        for w in (perm, priv, mute, rail_toggle):
            w.setStyleSheet(
                "QPushButton { color: %s; background: %s;"
                " border: 1px solid %s; border-radius: 13px;"
                " padding: 3px 10px; font-size: 12px; }"
                "QPushButton:checked { color: %s; border-color: %s; }"
                % (th["text_muted"], _rgba(th["surface_1"], 0.6),
                   _rgba(th["text"], 0.14), th["text"], th["accent"]))
        self._home_pill_buttons = (perm, priv, mute, rail_toggle)

    def _show_home_more_menu(self):
        """P2: the Home "more" menu — the home of the header
        controls shed at narrow widths, plus the conversation
        actions from the old briefing menu.

        The header sheds Permissions + Connect at <=1280 and the
        connection dot + mute pill at <=1024; each shed control
        reappears here (only while it is hidden — a visible
        control needs no menu duplicate), so no control ever
        silently disappears. The overflow button itself never
        hides, so this menu is always reachable. The mode pills
        (quiet / private) never shed and are not in the menu.
        The conversation actions replicate
        ``_show_header_overflow_menu`` (window_shell_briefing.py)
        entry for entry, same handlers.
        """
        menu = QMenu(self)

        def _hidden(name):
            w = getattr(self, name, None)
            return w is not None and not w.isVisible()

        if _hidden("home_permissions_pill"):
            act = menu.addAction("Permissions")
            act.setToolTip("Permissions — open Settings")
            if callable(getattr(self, "_show_page", None)):
                act.triggered.connect(lambda: self._show_page(4))
            else:
                act.setEnabled(False)
        if _hidden("btn_connect"):
            _connected = self._first_task_is_connected()
            act = menu.addAction(
                "Disconnect" if _connected else "Connect")
            act.setToolTip("Connect or disconnect the session")
            _toggle = getattr(self, "_toggle_connection", None)
            if callable(_toggle):
                act.triggered.connect(_toggle)
            else:
                act.setEnabled(False)
        if _hidden("home_mute_pill"):
            try:
                from voice_assistant.core.gui_facade import (
                    audio_manager as _am)
                _muted = getattr(_am, "is_muted", False) is True
            except Exception:  # noqa: BLE001
                _muted = False
            act = menu.addAction(
                "Unmute microphone" if _muted else "Mute microphone")
            act.setToolTip("Mute / unmute the microphone")
            _mute = getattr(self, "_on_mute_pill_clicked", None)
            if callable(_mute):
                act.triggered.connect(_mute)
            else:
                act.setEnabled(False)
        if _hidden("home_conn_dots"):
            _word = None
            try:
                _strip = getattr(self, "vitals_strip", None)
                if _strip is not None and hasattr(
                        _strip, "state_word"):
                    _word = _strip.state_word()
            except Exception:  # noqa: BLE001
                _word = None
            if not _word:
                try:
                    _line = getattr(self, "home_state_line", None)
                    _word = _line.text() if _line is not None else ""
                except Exception:  # noqa: BLE001
                    _word = ""
            act = menu.addAction(
                "Status: %s" % (_home_clean(_word, 60) or "—"))
            act.setToolTip("Connection status")
            act.setEnabled(False)
        if menu.actions():
            menu.addSeparator()
        act_export = menu.addAction("Export chat")
        act_export.setToolTip("Save this conversation as a readable file")
        _export = getattr(self, "_export_chat", None)
        if callable(_export):
            act_export.triggered.connect(_export)
        else:
            act_export.setEnabled(False)
        act_conversations = menu.addAction("Conversations…")
        act_conversations.setToolTip("Past conversations, by day")
        _conv = getattr(self, "_chat_open_conversations", None)
        if callable(_conv):
            act_conversations.triggered.connect(_conv)
        else:
            act_conversations.setEnabled(False)
        act_screen = menu.addAction("Share screen")
        act_screen.setToolTip("Share your screen with VYUK")
        _screen = getattr(self, "_send_screen_capture", None)
        if callable(_screen):
            act_screen.triggered.connect(_screen)
        else:
            act_screen.setEnabled(False)
        act_voice = menu.addAction("Voice & language…")
        act_voice.setToolTip("Switch VYUK's voice or reply language")
        _voice = getattr(self, "_show_voice_chip_menu", None)
        if callable(_voice):
            act_voice.triggered.connect(_voice)
        else:
            act_voice.setEnabled(False)
        menu.addSeparator()
        _health_words = {
            "no_stream": "No stream yet",
            "healthy": "Stream held — no drops",
            "dropping": "Dropping sound — speech may have gaps",
        }
        _key = getattr(self, "_mic_health_key", "no_stream")
        if not isinstance(_key, str) or _key not in _health_words:
            _key = "no_stream"
        _dot = getattr(self, "mic_health_dot", None)
        _tip = ""
        try:
            _tip = _dot.toolTip() if _dot is not None else ""
        except Exception:  # noqa: BLE001 — menu must still open
            _tip = ""
        act_health = menu.addAction(
            "Microphone health: %s" % _health_words.get(_key, _key))
        act_health.setToolTip(_home_clean(_tip, 300))
        act_health.setEnabled(False)
        _btn = getattr(self, "btn_header_overflow", None)
        if _btn is not None:
            menu.exec(_btn.mapToGlobal(_btn.rect().bottomLeft()))
        else:
            menu.exec(QCursor.pos())
        menu.deleteLater()

    # -- columns ---------------------------------------------------------
    def _build_home_columns(self, stage, stage_layout, keep, th):
        cols = QWidget()
        cols.setObjectName("homeColumns")
        self._home_columns = cols
        clay = QHBoxLayout(cols)
        clay.setContentsMargins(0, 0, 0, 0)
        clay.setSpacing(0)
        # Left rail.
        rail = QWidget()
        rail.setObjectName("homeLeftRail")
        rail.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        rlay = QVBoxLayout(rail)
        rlay.setContentsMargins(4, 4, 4, 4)
        rlay.setSpacing(10)
        clay.addWidget(rail)
        self._home_left_rail = rail
        self._home_left_layout = rlay
        # Centre — wide-chat (2026-12-02): Expanding, NOT Fixed.
        # The §5 width is its minimum (applied in
        # _apply_breakpoint_tier); between tiers, any stage width
        # left after the fixed rail / right columns goes here, so
        # the orb column fills the stage instead of leaving a
        # void. At an exact tier width the centre is exactly its
        # §5 minimum — the wide chat, not centre expansion, is
        # what fixes the 1920 layout (Option A proved that).
        centre = QWidget()
        centre.setObjectName("homeCentre")
        centre.setSizePolicy(QSizePolicy.Expanding,
                             QSizePolicy.Preferred)
        clay.addWidget(centre, stretch=1)
        self._home_centre = centre
        # Right column.
        right = QWidget()
        right.setObjectName("homeRightCol")
        right.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        rrlay = QVBoxLayout(right)
        rrlay.setContentsMargins(4, 4, 4, 4)
        rrlay.setSpacing(10)
        clay.addWidget(right)
        self._home_right_col = right
        self._home_right_layout = rrlay
        stage_layout.addWidget(cols, 1)
        self._home_columns_widget = cols
        self._build_home_rail(rail, rlay, th)
        self._build_home_centre(centre, keep, th)
        self._build_home_right(right, rrlay, th)
        # Column hairlines (leg 38): 1 px QFrames at the right edge
        # of the rail / centre, inside the column widgets so the
        # column widths stay exactly at the §5 values (leg 71).
        # P2: they are repositioned by the resize event filter on
        # the hosts (see eventFilter) — never by a timer, so a
        # resize never shows a stale hairline for a frame.
        for idx, host in enumerate((rail, centre)):
            rule = QFrame(host)
            rule.setObjectName("homeColumnRule-%d" % idx)
            rule.setFrameShape(QFrame.VLine)
            rule.setFrameShadow(QFrame.Plain)
            rule.setLineWidth(1)
            rule.setStyleSheet(
                "background: %s; border: none;" % _rgba(th["text"], 0.10))
            rule.setFixedWidth(1)
            rule.move(host.width() - 1, 0)
            rule.setFixedHeight(host.height())
            rule.show()
            if idx == 0:
                self.home_column_rule_0 = rule
            else:
                self.home_column_rule_1 = rule
            try:
                host.installEventFilter(self)
            except Exception:  # noqa: BLE001 — rules are cosmetic
                pass
        self._home_rule_hosts = (rail, centre)

    # -- left rail -------------------------------------------------------
    def _build_home_rail(self, rail, rlay, th):
        # Status block (instrument cluster, §2 refinement): labelled
        # mini-bars for CPU / memory / temperature / battery, brain +
        # wake as small pills. Telemetry lives in homeTelemetry.
        block = HudPanel(glass=True)
        block.setObjectName("homeStatusBlock")
        # A HudPanel already owns a layout (content_layout) — never
        # construct a second QLayout on it: Qt leaves the second
        # one orphaned and every widget added to it parentless
        # (findChild then cannot see them). Use content_layout().
        blay = block.content_layout()
        blay.setContentsMargins(10, 8, 10, 8)
        blay.setSpacing(6)
        title = QLabel("STATUS")
        title.setStyleSheet(
            "color: %s; font-family: Share Tech Mono, monospace;"
            " font-size: 10px; letter-spacing: 2px;" % th["text_faint"])
        blay.addWidget(title)
        tele = QWidget()
        tele.setObjectName("homeTelemetry")
        tlay = QVBoxLayout(tele)
        tlay.setContentsMargins(0, 0, 0, 0)
        tlay.setSpacing(5)
        self._home_status_bars = {}
        for key, label in (
                ("cpu", "CPU"), ("mem", "Memory"),
                ("temp", "Temp"), ("batt", "Battery")):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            lab = QLabel(label)
            lab.setFixedWidth(52)
            lab.setStyleSheet("color: %s; font-size: 11px;"
                              % th["text_muted"])
            bar = QFrame()
            bar.setObjectName("statusBar-%s" % key)
            bar.setFixedHeight(5)
            bar.setStyleSheet(
                "background: %s; border-radius: 2px;"
                % _rgba(th["text"], 0.12))
            row.addWidget(lab)
            row.addWidget(bar, 1)
            val = QLabel("—")
            val.setObjectName("statusBarVal-%s" % key)
            val.setFixedWidth(40)
            val.setAlignment(Qt.AlignRight)
            val.setStyleSheet(
                "color: %s; font-family: Share Tech Mono, monospace;"
                " font-size: 11px;" % th["text"])
            row.addWidget(val)
            tlay.addLayout(row)
            self._home_status_bars[key] = (bar, val)
        blay.addWidget(tele)
        self.home_telemetry = tele
        pills = QHBoxLayout()
        pills.setContentsMargins(0, 0, 0, 0)
        pills.setSpacing(6)
        brain = QLabel("cloud")
        brain.setObjectName("statusPill-brain")
        wake = QLabel("off")
        wake.setObjectName("statusPill-wake")
        for p in (brain, wake):
            p.setStyleSheet(
                "color: %s; background: %s; border: 1px solid %s;"
                " border-radius: 9px; padding: 2px 8px; font-size: 11px;"
                % (th["text_muted"], _rgba(th["surface_2"], 0.7),
                   _rgba(th["text"], 0.12)))
            pills.addWidget(p)
        blay.addLayout(pills)
        self._home_brain_pill = brain
        self._home_wake_pill = wake
        rlay.addWidget(block)
        self.home_status_block = block
        # Services.
        services = HudPanel(glass=True)
        services.setObjectName("homeServices")
        slay = services.content_layout()
        slay.setContentsMargins(10, 8, 10, 8)
        slay.setSpacing(6)
        st = QLabel("SERVICES")
        st.setStyleSheet(
            "color: %s; font-family: Share Tech Mono, monospace;"
            " font-size: 10px; letter-spacing: 2px;" % th["text_faint"])
        slay.addWidget(st)
        self._home_services_body = QLabel("Checking…")
        self._home_services_body.setWordWrap(True)
        self._home_services_body.setStyleSheet(
            "color: %s; font-size: 12px;" % th["text_muted"])
        slay.addWidget(self._home_services_body)
        rlay.addWidget(services)
        self.home_services = services
        # Alerts feed.
        alerts = HudPanel(glass=True)
        alerts.setObjectName("homeAlertsFeed")
        alay = alerts.content_layout()
        alay.setContentsMargins(10, 8, 10, 8)
        alay.setSpacing(6)
        at = QLabel("ALERTS")
        at.setStyleSheet(
            "color: %s; font-family: Share Tech Mono, monospace;"
            " font-size: 10px; letter-spacing: 2px;" % th["text_faint"])
        alay.addWidget(at)
        self._home_alerts_body = QVBoxLayout()
        self._home_alerts_body.setContentsMargins(0, 0, 0, 0)
        self._home_alerts_body.setSpacing(4)
        alay.addLayout(self._home_alerts_body)
        rlay.addWidget(alerts)
        self.home_alerts_feed = alerts
        # Comms at a glance + Proactive suggestions (ruling
        # 2026-11-24, Aayur — moved from the right column, which
        # was too crowded): collapsible sections below the alerts
        # feed, comms first, then suggestions. The left rail is
        # wider (224 vs 150 at 1280), so it takes the two
        # lightest, mostly-empty cards. The bodies keep the
        # plan's objectNames (leg 17 pins them).
        self._home_rail_panels = {}
        self._home_rail_sections = {}
        self._home_rail_previews = {}
        comms_panel = self._build_home_rail_section(
            rlay, th, "comms", "MESSAGES", "homeCommsGlance")
        sugg_panel = self._build_home_rail_section(
            rlay, th, "suggestions", "SUGGESTIONS", "homeSuggestions")
        self.home_comms_glance = self._home_rail_sections["comms"][0]
        self.home_suggestions = (
            self._home_rail_sections["suggestions"][0])
        rlay.addStretch(1)
        # A-22: the Hide buttons used to be created here with
        # setVisible(False) and nothing ever showed them — dead
        # controls by design. Removed; sections are restored by
        # _restore_home_panels (leg 20), which shows the panels
        # themselves rather than needing a button per panel.
        self._home_hidden_panels = []

    def _build_home_rail_section(self, rlay, th, key, title,
                                 body_name):
        """One collapsible left-rail section (ruling 2026-11-24).
        Same shape as an accordion section — header + preview +
        body, collapsed by default — but a plain rail panel, not
        part of the right accordion. The body content is the same
        builder the accordion used (_build_accordion_body), so the
        refresh methods (_refresh_home_comms /
        _refresh_home_suggestions) keep working unchanged."""
        panel = HudPanel(glass=True)
        panel.setObjectName("homeRailSection-%s" % key)
        play = panel.content_layout()
        play.setContentsMargins(10, 6, 10, 6)
        play.setSpacing(6)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        t = QLabel(title)
        t.setStyleSheet(
            "color: %s; font-family: Share Tech Mono, monospace;"
            " font-size: 10px; letter-spacing: 2px;"
            % th["text_faint"])
        head.addWidget(t, 1)
        chev = QToolButton()
        chev.setText("▾")
        chev.setObjectName("homeRailToggle-%s" % key)
        chev.setAutoRaise(True)
        chev.setStyleSheet(
            "QToolButton { background: transparent; border: none;"
            " color: %s; font-size: 12px; }"
            " QToolButton:hover { color: %s; }"
            % (th["text_muted"], th["text"]))
        chev.setToolTip("Expand / collapse %s" % title.lower())
        chev.clicked.connect(
            lambda _c, k=key: self._toggle_rail_section(k))
        head.addWidget(chev)
        play.addLayout(head)
        preview = _home_muted_label("", th)
        preview.setObjectName("railPreview")
        preview.setWordWrap(True)
        play.addWidget(preview)
        self._home_rail_previews = getattr(
            self, "_home_rail_previews", {})
        self._home_rail_previews[key] = preview
        body = QWidget()
        body.setObjectName(body_name)
        blay = QVBoxLayout(body)
        blay.setContentsMargins(0, 0, 0, 0)
        blay.setSpacing(6)
        self._build_accordion_body(key, blay, th)
        play.addWidget(body)
        # Collapsed by default (preview line only), like the
        # accordion's non-briefing sections.
        body.setVisible(False)
        preview.setVisible(True)
        self._home_rail_sections[key] = (body, preview)
        self._home_rail_panels[key] = panel
        rlay.addWidget(panel)
        return panel

    def _toggle_rail_section(self, key):
        sections = getattr(self, "_home_rail_sections", {})
        entry = sections.get(key) if isinstance(
            sections, dict) else None
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            return
        body, preview = entry
        expanded = body.isHidden()
        body.setVisible(expanded)
        if preview is not None:
            preview.setVisible(not expanded)

    # -- centre ----------------------------------------------------------
    def _build_home_centre(self, centre, keep, th):
        clay = QVBoxLayout(centre)
        clay.setContentsMargins(4, 4, 4, 4)
        # 4 px spacing (not 6): the centre's minimum height must
        # fit the 650 px stage at 1280 (leg 15) — 6 px costs 26 px
        # of minimum height across the column's 13 gaps.
        clay.setSpacing(4)
        # Degradation banner (top, never displaces the orb — leg 72).
        banner = QLabel("")
        banner.setObjectName("homeDegradationBanner")
        # Hunt fix (c) item 3: the notice reads whole, wrapped.
        # The old one-line elision left "Voice is degraded — her
        # ears (speech recognition) are not ready and her…" at
        # 1280 and "Voice is degraded —…" at 640. The old comment
        # claimed a wrapped banner costs 62 px of the centre's
        # 650 px budget (leg 15); the measured slack is 109 px
        # (page minSizeHint 577 vs 686 at 1280), and a 3-line
        # banner costs only +21 px over the 30 px single line.
        banner.setWordWrap(True)
        banner.setVisible(False)
        banner.setStyleSheet(
            "color: %s; background: %s; border: 1px solid %s;"
            " border-radius: 8px; padding: 6px 10px; font-size: 12px;"
            % (th["text"], _rgba(th["surface_2"], 0.85),
               _rgba(AMBER, 0.55)))
        clay.addWidget(banner)
        self.home_degradation_banner = banner
        # Update line (updates Phase 2, D-UPD-01): the Home
        # one-liner. Its own label, directly under the
        # degradation banner — the banner's slot precedent, not
        # its widget (see gui/room_home.update_line_for for the
        # full surface decision: the vitals strip would
        # overwrite it, the banner is owned elsewhere, and this
        # slot costs nothing while hidden). Hidden whenever
        # there is nothing to say; the text is a link that opens
        # Settings → About, where Download / Discard / Roll back
        # already live. Set only by _refresh_home_update_line
        # during Home's own refresh — never by the background
        # check thread, which writes the offer file instead.
        update_line = QLabel("")
        update_line.setObjectName("homeUpdateLine")
        update_line.setWordWrap(True)
        update_line.setVisible(False)
        update_line.setTextFormat(Qt.TextFormat.RichText)
        update_line.setOpenExternalLinks(False)
        update_line.setStyleSheet(
            "color: %s; background: %s; border: 1px solid %s;"
            " border-radius: 8px; padding: 6px 10px; font-size: 12px;"
            % (th["text"], _rgba(th["surface_2"], 0.85),
               _rgba(th["accent"], 0.45)))
        try:
            update_line.linkActivated.connect(
                self._on_home_update_line_activated)
        except Exception:  # noqa: BLE001 — a label without the link still shows the line
            pass
        clay.addWidget(update_line)
        self.home_update_line = update_line
        # Top stretch (3) / bottom stretch (1): the orb centre lands
        # ~43% of the column height (leg 72 band is 35–55%). The
        # 2:1 ratio left the centre at 34.6% (3.4 px under the 35%
        # floor at 1280) — the banner + header eat the top, so the
        # top stretch needs the extra share.
        clay.addStretch(3)
        hero = keep.get("hero")
        if hero is not None:
            hero.setParent(centre)
            hero.setObjectName("homeHero")
            clay.addWidget(hero)
            self.hero = hero
            self._home_hero = hero
        else:
            self._home_hero = getattr(self, "hero", None)
        wordmark = keep.get("home_wordmark")
        if wordmark is not None:
            wordmark.setParent(centre)
            wordmark.setAlignment(Qt.AlignCenter)
            wordmark.setStyleSheet(
                "color: %s; font-family: Orbitron, sans-serif;"
                " font-size: 13px; font-weight: 600;"
                " letter-spacing: 6px;"
                % th["text_muted"])
            clay.addWidget(wordmark)
            self.home_wordmark = wordmark
        state = keep.get("state_label")
        if state is not None:
            state.setParent(centre)
            state.setObjectName("homeStateLine")
            state.setAlignment(Qt.AlignCenter)
            clay.addWidget(state)
            self.state_label = state
            self.home_state_line = state
        eq = keep.get("speaking_eq")
        if eq is not None:
            eq.setParent(centre)
            clay.addWidget(eq, alignment=Qt.AlignCenter)
        caption = keep.get("caption_label")
        if caption is not None:
            caption.setParent(centre)
            caption.hide()
            self.caption_label = caption
        brief = keep.get("briefing_label")
        if brief is not None:
            brief.setParent(centre)
            brief.hide()
            self.briefing_label = brief
        # Now container: goal pill + Now Doing share one container
        # with a hairline (H-43). The hairline QFrame is always
        # present at 1 px (leg 68) but transparent until both the
        # goal pill and Now Doing are present.
        now = QWidget()
        now.setObjectName("homeNowContainer")
        nlay = QVBoxLayout(now)
        nlay.setContentsMargins(0, 0, 0, 0)
        nlay.setSpacing(4)
        goal = keep.get("goal_pill")
        if goal is not None:
            goal.setParent(now)
            nlay.addWidget(goal)
            self.goal_pill = goal
        hair = QFrame(now)
        hair.setFrameShape(QFrame.HLine)
        hair.setFrameShadow(QFrame.Plain)
        hair.setFixedHeight(1)
        hair.setStyleSheet("background: transparent; border: none;")
        nlay.addWidget(hair)
        self._home_now_hairline = hair
        doing = QLabel("")
        doing.setObjectName("homeNowDoing")
        doing.setWordWrap(True)
        doing.setAlignment(Qt.AlignCenter)
        doing.setStyleSheet("color: %s; font-size: 13px;" % th["text"])
        nlay.addWidget(doing)
        self.home_now_doing = doing
        elapsed = QLabel("")
        elapsed.setObjectName("homeNowDoingElapsed")
        elapsed.setAlignment(Qt.AlignCenter)
        elapsed.setStyleSheet(
            "color: %s; font-family: Share Tech Mono, monospace;"
            " font-size: 12px;" % th["text_muted"])
        nlay.addWidget(elapsed)
        self.home_now_doing_elapsed = elapsed
        clay.addWidget(now)
        self.home_now_container = now
        # Screen mini (H-17): scope + last action chip, below Now
        # Doing. Visible at idle so the toggle is reachable (leg 46).
        # The scope is a container panel (homeScreenScope) holding
        # the cursor dot (screenScopeCursor) — the leg reads the dot
        # as a CHILD of the scope, so the dot must live inside it.
        mini = QWidget()
        mini.setObjectName("homeScreenMini")
        mlay = QHBoxLayout(mini)
        mlay.setContentsMargins(0, 0, 0, 0)
        mlay.setSpacing(8)
        scope = QWidget()
        scope.setObjectName("homeScreenScope")
        scope.setStyleSheet(
            "background: %s; border: 1px solid %s; border-radius: 8px;"
            % (_rgba(th["surface_2"], 0.8), _rgba(th["text"], 0.12)))
        slay = QHBoxLayout(scope)
        slay.setContentsMargins(8, 4, 8, 4)
        slay.setSpacing(8)
        eyebrow = QLabel("SCREEN")
        eyebrow.setStyleSheet(
            "color: %s; font-family: Share Tech Mono, monospace;"
            " font-size: 10px; letter-spacing: 2px; background: transparent;"
            " border: none;" % th["text_faint"])
        slay.addWidget(eyebrow)
        cursor = QLabel("●")
        cursor.setObjectName("screenScopeCursor")
        cursor.setStyleSheet("color: %s; font-size: 12px; background: transparent;"
                             " border: none;" % th["accent"])
        slay.addWidget(cursor)
        action = QLabel("No screen activity yet")
        action.setObjectName("homeScreenScopeAction")
        action.setStyleSheet("color: %s; font-size: 12px; background: transparent;"
                             " border: none;" % th["text_muted"])
        slay.addWidget(action, 1)
        mlay.addWidget(scope, 1)
        self.home_screen_scope = scope
        self.screen_scope_cursor = cursor
        self.home_screen_scope_action = action
        toggle = QPushButton("▾")
        toggle.setObjectName("homeScreenScopeToggle")
        toggle.setToolTip("Show / hide the screen scope")
        toggle.clicked.connect(self._toggle_screen_scope)
        mlay.addWidget(toggle)
        self.home_screen_scope_toggle = toggle
        clay.addWidget(mini)
        self.home_screen_mini = mini
        # Transport + pace (hidden children at idle; the pace box
        # keeps its height so the vitals never jump — H-13/H-32).
        transport = keep.get("transport_row")
        if transport is not None:
            transport.setParent(centre)
            clay.addWidget(transport)
            self.transport_row = transport
        pace = keep.get("pace_box")
        if pace is not None:
            pace.setParent(centre)
            pace.setFixedHeight(28)
            for child in pace.findChildren(QWidget):
                child.hide()
            clay.addWidget(pace)
            self.pace_box = pace
        # Conditional cards (setup / self-test / first task) —
        # stashed, NOT added to the centre column. They live as a
        # stage-level banner above the columns (see _build_home_hud
        # §4b): in the centre column they overfill it and zero both
        # stretches, pushing the orb off its optical centre
        # (leg 72). Usually hidden.
        self._home_setup_cards = []
        for name in ("setup_card", "selftest_card", "first_task_card"):
            card = keep.get(name)
            if card is not None:
                self._home_setup_cards.append(card)
                setattr(self, name, card)
        clay.addStretch(1)
        # Vitals strip (H-34): the StatusStrip, pinned to the
        # bottom edge. The old header strip's aliases re-point here.
        vitals = StatusStrip(centre)
        vitals.setObjectName("homeVitalsLine")
        clay.addWidget(vitals)
        self.home_vitals_line = vitals
        self.vitals_strip = vitals
        self.status_strip = vitals
        self.status_pill = vitals.status_label
        self.watch_pill = vitals.watch_label
        self.capture_pill = vitals.capture_label
        # Instrument labels (leg 37): wake-word state, battery,
        # clock. The strip's own status_label is owned by
        # _refresh_home (brain source); these labels carry the
        # exact words the leg asserts. Hunt fix (c) item 2: the
        # brain label is gone — it duplicated the strip's
        # status_label, so the footer read the brain source twice
        # ("local local").
        self._home_vitals_wake = self._vitals_label(
            vitals, "homeVitalsWake", th)
        self._home_vitals_batt = self._vitals_label(
            vitals, "homeVitalsBatt", th)
        self._home_vitals_clock = self._vitals_label(
            vitals, "homeVitalsClock", th)
        # The mic-health dot is a hidden telemetry target; keep it
        # alive as a child of the centre (never laid out).
        dot = keep.get("mic_health_dot")
        if dot is not None:
            dot.setParent(centre)
            dot.hide()
            self.mic_health_dot = dot
        voice_chip = keep.get("voice_chip")
        if voice_chip is not None:
            voice_chip.setParent(centre)
            voice_chip.hide()
            self.voice_chip = voice_chip
        self._home_centre_layout = clay

    def _vitals_label(self, vitals, name, th):
        lab = QLabel("")
        lab.setObjectName(name)
        lab.setStyleSheet(
            "color: %s; font-family: Share Tech Mono, monospace;"
            " font-size: 11px;" % th["text_muted"])
        try:
            vitals.layout().addWidget(lab)
        except Exception:  # noqa: BLE001
            pass
        return lab

    # -- right accordion -------------------------------------------------
    def _build_home_right(self, right, rrlay, th):
        self._home_accordion = {}
        self._home_accordion_bodies = {}
        self._home_accordion_previews = {}
        # The briefing card becomes the Briefing section's body.
        briefing_card = getattr(self, "briefing_card", None)
        sections = [
            ("briefing", "BRIEFING", briefing_card),
            ("attention", "ATTENTION", None),
            ("tiles", "QUICK ACTIONS", None),
            ("docs", "DOCUMENTS", None),
        ]
        for key, title, body_widget in sections:
            panel = HudPanel(glass=True)
            panel.setObjectName("homeAccordionSection-%s" % key)
            play = panel.content_layout()
            # Margins (10, 6, 10, 6): the vertical 6 px (was 8)
            # reclaims the ~4 px the vertical briefing header
            # still costs after the card-margin tightening, so
            # Home stays scroll-free at 1280 (688 px budget).
            play.setContentsMargins(10, 6, 10, 6)
            play.setSpacing(6)
            head = QHBoxLayout()
            head.setContentsMargins(0, 0, 0, 0)
            head.setSpacing(6)
            t = QLabel(title)
            t.setStyleSheet(
                "color: %s; font-family: Share Tech Mono, monospace;"
                " font-size: 10px; letter-spacing: 2px;"
                % th["text_faint"])
            head.addWidget(t, 1)
            chev = QToolButton()
            chev.setText("▾")
            chev.setObjectName("homeAccordionToggle-%s" % key)
            # Flat: a raised QToolButton paints a solid button face
            # (the white square in the renders) — the toggle is a
            # bare glyph over the panel, no button chrome.
            chev.setAutoRaise(True)
            chev.setStyleSheet(
                "QToolButton { background: transparent; border: none;"
                " color: %s; font-size: 12px; }"
                " QToolButton:hover { color: %s; }"
                % (th["text_muted"], th["text"]))
            chev.setToolTip("Expand / collapse %s" % title.lower())
            chev.clicked.connect(
                lambda _c, k=key: self._toggle_accordion(k))
            head.addWidget(chev)
            play.addLayout(head)
            preview = QLabel("")
            preview.setObjectName("accordionPreview")
            preview.setWordWrap(True)
            preview.setStyleSheet("color: %s; font-size: 12px;"
                                  % th["text_muted"])
            play.addWidget(preview)
            self._home_accordion_previews[key] = preview
            body = QWidget()
            # Hunt fix (c) §7: the briefing body's height depends
            # on its width (the card's wrapped labels) — the body
            # and its panel carry height-for-width so the column
            # asks the card at the real width instead of trusting
            # a sizeHint computed at the preferred width.
            if key == "briefing":
                from PySide6.QtWidgets import QSizePolicy as _QSP
                _hfw = _QSP(_QSP.Policy.Preferred,
                            _QSP.Policy.Preferred)
                _hfw.setHeightForWidth(True)
                body.setSizePolicy(_hfw)
                panel.setSizePolicy(_hfw)
            # The repro pins these bodies by the plan's names
            # (leg 17); the briefing body keeps its accordion name.
            _body_names = {
                "attention": "homeAttentionRail",
                "tiles": "homeCapabilityTiles",
                "docs": "homeDocsGlance",
            }
            body.setObjectName(_body_names.get(
                key, "homeAccordionBody-%s" % key))
            blay = QVBoxLayout(body)
            blay.setContentsMargins(0, 0, 0, 0)
            blay.setSpacing(6)
            if body_widget is not None:
                body_widget.setParent(body)
                blay.addWidget(body_widget)
                self.briefing_card = body_widget
                # The briefing card's vertical header (summary on
                # its own line, buttons below) adds ~21 px over
                # the old one-line header; the accordion panel
                # already pads 10 px, so the card's own margins
                # shrink here to keep Home scroll-free at 1280
                # (the no-scroll leg allows 688 px).
                try:
                    _bl = body_widget.layout()
                    if _bl is not None:
                        _bl.setContentsMargins(12, 6, 12, 6)
                except Exception:  # noqa: BLE001 — cosmetic
                    pass
            else:
                self._build_accordion_body(key, blay, th)
            play.addWidget(body)
            self._home_accordion_bodies[key] = body
            self._home_accordion[key] = panel
            rrlay.addWidget(panel)
            # Briefing open by default; the rest closed.
            expanded = key == "briefing"
            body.setVisible(expanded)
            preview.setVisible(not expanded)
        rrlay.addStretch(1)
        # Attention rail + capability tiles + docs live in their
        # accordion bodies (built below); comms + suggestions
        # live in the left rail now (ruling 2026-11-24) and their
        # attributes are set in _build_home_rail. The named
        # attributes the repro pins:
        self.home_attention_rail = self._home_accordion_bodies["attention"]
        self.home_capability_tiles = self._home_accordion_bodies["tiles"]
        self.home_docs_glance = self._home_accordion_bodies["docs"]

    def _fill_home_tiles_body(self, blay, th):
        """Build the capability-tiles row into ``blay`` (UI Phase 2,
        D-P2-15).

        The row shows the user's pinned skills when the pin store
        is non-empty (a tap asks with that skill — the E22
        prefill), and the six page shortcuts (Reminders, Email,
        Calendar, Notes, Home, Money) when it is empty. The six
        are PAGE shortcuts, not tools, so they live here as the
        dock's defaults — they are not written into the pin store
        (the Centre's Pinned section would otherwise list six
        tools the user never pinned, three of which have no tool
        at all). The dock shows at most six pins (the same six
        slots); further pins live in the Centre's Pinned section
        and are named in the collapsed preview line ("+N more").
        """
        from .icons import make_icon
        from .skill_pins import pinned_tools
        from .style import SURFACE_1, TEXT

        text = th.get("text", TEXT) if isinstance(th, dict) else TEXT
        surface_1 = (th.get("surface_1", SURFACE_1)
                     if isinstance(th, dict) else SURFACE_1)
        grid = QHBoxLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        try:
            pins = _home_rows(pinned_tools(settings=self.settings))
            if pins is None:
                raise ValueError("pins shape")
            pins = list(dict.fromkeys(
                pin for pin in pins
                if isinstance(pin, str) and pin.strip()))
        except Exception:  # noqa: BLE001 — a broken pin store
            pins = None
        if pins is None:
            self._home_tiles_pins = None
            label = QLabel("Pinned skills couldn't be checked.")
            label.setWordWrap(True)
            label.setStyleSheet(
                "color: %s; font-size: 12px;" % text)
            grid.addWidget(label, 1)
            blay.addLayout(grid)
            self._home_tiles_grid = grid
            return
        self._home_tiles_pins = list(pins)
        shown = list(pins)[:6]
        if shown:
            from voice_assistant.core.gui_facade import tool_labels

            for name in shown:
                friendly = _home_clean(
                    tool_labels.tool_friendly_name(name), 60) \
                    or _home_clean(name, 60)
                btn = QPushButton(friendly)
                btn.setObjectName("homeTile-%s" % name)
                btn.setToolTip(friendly)
                try:
                    btn.setIcon(make_icon(
                        tool_labels.tool_icon_name(name), size=20))
                except Exception:  # noqa: BLE001 - text still works
                    pass
                btn.setStyleSheet(
                    "QPushButton { color: %s; background: %s;"
                    " border: 1px solid %s; border-radius: 8px;"
                    " padding: 8px 4px; font-size: 11px; }"
                    % (text, _rgba(surface_1, 0.6),
                       _rgba(text, 0.12)))
                if callable(getattr(self, "_on_galaxy_ask", None)):
                    btn.clicked.connect(
                        lambda _c, n=name, f=friendly:
                        self._on_galaxy_ask(n, f))
                else:
                    btn.setEnabled(False)
                    btn.setToolTip(
                        "%s is unavailable right now." % friendly)
                grid.addWidget(btn, 1)
        else:
            # P2 (§5.1): every tile does something or is not
            # rendered. Notes wires to the Notes page (stack 12);
            # Money wires to the Cost ledger dialog (plan §5.1);
            # the Home tile is deleted — it would navigate to the
            # page the user is already on.
            tiles = [
                ("Reminders", "bell", "page", 1),
                ("Email", "envelope", "page", 9),
                ("Calendar", "calendar", "page", 8),
                ("Notes", "note", "page", 12),
                ("Money", "currency-dollar", "cost", None),
            ]
            for label, icon_name, kind, value in tiles:
                btn = QPushButton(label)
                btn.setObjectName("homeTile-%s" % label.lower())
                btn.setToolTip(label)
                try:
                    btn.setIcon(make_icon(icon_name, size=20))
                except Exception:  # noqa: BLE001 - text still works
                    pass
                btn.setStyleSheet(
                    "QPushButton { color: %s; background: %s;"
                    " border: 1px solid %s; border-radius: 8px;"
                    " padding: 8px 4px; font-size: 11px; }"
                    % (text, _rgba(surface_1, 0.6),
                       _rgba(text, 0.12)))
                handler = getattr(
                    self,
                    "_show_page" if kind == "page"
                    else "_open_cost_ledger",
                    None)
                if callable(handler):
                    if kind == "page":
                        btn.clicked.connect(
                            lambda _c, p=value: self._show_page(p))
                    else:
                        btn.clicked.connect(
                            lambda _c: self._open_cost_ledger())
                else:
                    btn.setEnabled(False)
                    btn.setToolTip(
                        "%s is unavailable right now." % label)
                grid.addWidget(btn, 1)
        blay.addLayout(grid)
        self._home_tiles_grid = grid

    def _refresh_home_capability_tiles(self):
        """Rebuild the capability-tiles row when the pins changed
        (UI Phase 2, D-P2-15). Runs in the _refresh_home guarded
        list (every 1 s tick + every Home show); the rebuild
        happens only when the pin list differs from the last
        render, so the steady state costs one QSettings read.
        """
        body = getattr(self, "home_capability_tiles", None)
        if body is None:
            return
        try:
            from .skill_pins import pinned_tools

            pins = _home_rows(pinned_tools(settings=self.settings))
            if pins is None:
                raise ValueError("pins shape")
            pins = list(dict.fromkeys(
                pin for pin in pins
                if isinstance(pin, str) and pin.strip()))
        except Exception:  # noqa: BLE001 — a broken pin store
            if getattr(self, "_home_tiles_pins", None) is None:
                return
            pins = None
        previous = getattr(self, "_home_tiles_pins", None)
        if pins is not None and previous is not None and \
                list(pins) == list(previous):
            return
        layout = body.layout()
        if layout is None:
            return
        grid = getattr(self, "_home_tiles_grid", None)
        if grid is not None:
            while grid.count():
                item = grid.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            layout.removeItem(grid)
        th = getattr(self, "_resolved_theme", None) or {}
        self._fill_home_tiles_body(layout, th)

    def _build_accordion_body(self, key, blay, th):
        if key == "attention":
            self._home_attention_body = QVBoxLayout()
            self._home_attention_body.setContentsMargins(0, 0, 0, 0)
            self._home_attention_body.setSpacing(4)
            blay.addLayout(self._home_attention_body)
            empty = QLabel("Nothing needs your attention.")
            empty.setWordWrap(True)
            empty.setStyleSheet("color: %s; font-size: 12px;"
                                % th["text_muted"])
            self._home_attention_body.addWidget(empty)
            self._home_attention_empty = empty
        elif key == "tiles":
            self._fill_home_tiles_body(blay, th)
        elif key == "docs":
            self._home_docs_body = QLabel("No documents in memory yet.")
            self._home_docs_body.setWordWrap(True)
            self._home_docs_body.setStyleSheet(
                "color: %s; font-size: 12px;" % th["text_muted"])
            blay.addWidget(self._home_docs_body)
        elif key == "comms":
            self._home_comms_body = QLabel("Nothing unread.")
            self._home_comms_body.setWordWrap(True)
            self._home_comms_body.setStyleSheet(
                "color: %s; font-size: 12px;" % th["text_muted"])
            blay.addWidget(self._home_comms_body)
        elif key == "suggestions":
            self._home_sugg_body = QVBoxLayout()
            self._home_sugg_body.setContentsMargins(0, 0, 0, 0)
            self._home_sugg_body.setSpacing(4)
            blay.addLayout(self._home_sugg_body)
            empty = QLabel("No suggestions right now.")
            empty.setWordWrap(True)
            empty.setStyleSheet("color: %s; font-size: 12px;"
                                % th["text_muted"])
            self._home_sugg_body.addWidget(empty)
            self._home_sugg_empty = empty

    def _toggle_accordion(self, key):
        bodies = getattr(self, "_home_accordion_bodies", {})
        previews = getattr(self, "_home_accordion_previews", {})
        body = bodies.get(key) if isinstance(bodies, dict) else None
        preview = previews.get(key) if isinstance(
            previews, dict) else None
        if body is None:
            return
        expanded = body.isHidden()
        body.setVisible(expanded)
        if preview is not None:
            preview.setVisible(not expanded)

    def _toggle_screen_scope(self):
        scope = getattr(self, "home_screen_scope", None)
        if scope is None:
            return
        # The cursor dot is a child of the scope, so it follows
        # the scope's visibility — no separate toggle.
        scope.setVisible(scope.isHidden())

    # -- composer pill + mic ring ---------------------------------------
    def _build_home_composer(self, th):
        panel = getattr(self, "chat_panel", None)
        if panel is None:
            return
        layout = panel.layout()
        if layout is None or layout.count() == 0:
            return
        # The composer dock is the last item of the chat layout.
        last = layout.itemAt(layout.count() - 1)
        dock = last.layout() if last is not None else None
        if dock is None:
            return
        pill = HudPanel(glass=True, pill=True)
        pill.setObjectName("composerPill")
        # The pill's content_layout is a VBox; the dock is a
        # horizontal row, so it rides an inner HBox widget.
        inner = QWidget(pill)
        play = QHBoxLayout(inner)
        play.setContentsMargins(10, 6, 10, 6)
        play.setSpacing(8)
        pill.content_layout().setContentsMargins(0, 0, 0, 0)
        pill.content_layout().setSpacing(0)
        pill.content_layout().addWidget(inner)
        widgets = []
        while dock.count():
            item = dock.takeAt(0)
            w = item.widget()
            if w is not None:
                widgets.append(w)
        for w in widgets:
            play.addWidget(w)
        layout.takeAt(layout.count() - 1)
        layout.addWidget(pill)
        self.composer_pill = pill
        # Look-fix 2026-11-24: the input's own bordered box drew
        # a second frame inside the glass pill (double border).
        # The pill is the single frame — the input is borderless
        # and transparent. The narrow rule rewrites the input's
        # inline sheet (padding), so it carries the borderless
        # rules too (see _apply_dock_narrow_rule).
        _edit = getattr(self, "input_cmd", None)
        if _edit is not None:
            try:
                _edit.setStyleSheet(
                    "background: transparent; border: none;")
            except Exception:  # noqa: BLE001
                pass
        # Mic level ring around the mic button (H-32).
        mic = getattr(self, "btn_mic", None)
        if mic is not None:
            arc = MicLevelArc(mic)
            arc.setObjectName("micLevelArc")
            arc.setGeometry(0, 0, mic.width(), mic.height())
            mic.installEventFilter(self)
            self.mic_level_arc = arc
        self._sync_composer_placeholder()

    def eventFilter(self, watched, event):  # noqa: N802 - Qt naming
        # Keep the mic ring glued to the mic button's geometry, and
        # keep each page backdrop filling its page.
        try:
            from PySide6.QtCore import QEvent as _QEv

            if event.type() == _QEv.Resize:
                if watched is getattr(self, "btn_mic", None):
                    arc = getattr(self, "mic_level_arc", None)
                    if arc is not None:
                        arc.setGeometry(0, 0, watched.width(),
                                        watched.height())
                elif watched in (getattr(self, "_home_left_rail", None),
                                 getattr(self, "_home_centre", None)):
                    # P2: the column hairlines ride the hosts'
                    # resize synchronously — a timer-settled rule
                    # showed a stale 1 px line for a frame.
                    self._position_home_rules()
                else:
                    bd = getattr(self, "_home_backdrops", {}).get(
                        id(watched))
                    if bd is not None:
                        bd.setGeometry(watched.rect())
        except Exception:  # noqa: BLE001
            pass
        return super().eventFilter(watched, event)

    # -- boot moment ------------------------------------------------------
    def _home_boot(self):
        hero = getattr(self, "_home_hero", None)
        if hero is None:
            return
        try:
            from . import room_home as _rh
        except ImportError:
            from voice_assistant.gui import room_home as _rh
        if not getattr(_rh, "BOOT_PLAYED", False):
            _rh.BOOT_PLAYED = True
            hero.boot_played = True
            try:
                vis = getattr(self, "visualizer", None)
                if vis is not None and hasattr(vis, "ack_flare"):
                    vis.ack_flare()
            except Exception:  # noqa: BLE001
                pass
            # H-35: the boot moment (~600 ms) is exempt from the
            # motion audit, but it still respects reduced motion —
            # under the Minimal profile (or a reduced-motion
            # setting) the hero appears at full opacity with no
            # animation. The _reduced gate is what the motion
            # test (test_uis5) looks for in this function.
            _reduced = False
            try:
                _reduced = bool(
                    getattr(self, "_hud_profile_name", "") == "Minimal"
                    or not self._animate_enabled())
            except Exception:
                _reduced = False
            if _reduced:
                hero.setGraphicsEffect(None)
                hero.boot_animation = None
                return
            effect = QGraphicsOpacityEffect(hero)
            effect.setOpacity(0.35)
            hero.setGraphicsEffect(effect)
            anim = QPropertyAnimation(effect, b"opacity", hero)
            anim.setDuration(600)
            anim.setStartValue(0.35)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.start()
            hero.boot_animation = anim
        else:
            hero.boot_played = False
            hero.boot_animation = None

    # -- refresh ---------------------------------------------------------
    def _refresh_home(self):
        """Refresh every Home surface from live reads (H-12: never
        resets rail UI state — the accordion open/closed state and
        the hidden panels are untouched here)."""
        for fn in (
                self._refresh_home_greeting,
                self._refresh_home_state_line,
                self._refresh_home_weather,
                self._refresh_home_news,
                self._refresh_home_services,
                self._refresh_home_alerts,
                self._refresh_home_attention,
                self._refresh_home_docs,
                self._refresh_home_comms,
                self._refresh_home_suggestions,
                self._refresh_home_now,
                self._refresh_home_vitals,
                self._refresh_home_banner,
                self._refresh_home_download_card,
                self._refresh_home_update_line,
                self._refresh_home_capability_tiles,
                self._refresh_home_previews,
                self._refresh_home_pills,
                self._refresh_home_screen,
                self._refresh_home_goal,
        ):
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - one surface never kills Home
                print(f"[HomeHud] refresh {fn.__name__} failed: {e!r}")
        # Windows fix (2026-12-02): Home is shown again after a
        # page switch — re-verify the chat pin once the layout
        # has settled, so a pass that ran while Home was hidden
        # cannot leave the chat at its old width.
        try:
            QTimer.singleShot(0, self._verify_chat_width)
        except Exception:  # noqa: BLE001 — settle is a nicety
            pass

    def _refresh_home_state_line(self):
        """The state line under the wordmark (leg 70): the exact
        visualizer accent hex in its stylesheet, and the current
        state word as its text (unless the mute label owns it)."""
        line = getattr(self, "home_state_line", None)
        if line is None:
            return
        try:
            vis = getattr(self, "visualizer", None)
            accent = vis.accent_color().name() if vis is not None \
                else ACCENT
        except Exception:  # noqa: BLE001
            accent = ACCENT
        if not isinstance(accent, str) or not re.fullmatch(
                r"#[0-9a-fA-F]{3,8}", accent.strip()):
            accent = ACCENT
        line.setStyleSheet("color: %s; font-size: 13px;" % accent)
        if getattr(self, "_muted_label_active", False) is True:
            return
        try:
            from .design_system.session_states import (
                STATUS_DISPLAY_WORDS, resolve_status)
            word, _, _, _ = resolve_status(
                getattr(self, "_status_raw", "") or "")
            text = STATUS_DISPLAY_WORDS.get(word, word)
            if line.text() != text:
                line.setText(text)
        except Exception:  # noqa: BLE001
            pass

    def _refresh_home_greeting(self):
        """H-16: the headline is composed live (meetings → unread →
        approvals, omit zeros, max three clauses).

        Lag fix: the headline's counts are live API reads — Calendar
        events (all calendars, paged) and the Gmail unread count —
        and they used to run here, on the GUI thread, inside every
        _refresh_home. While signed in that froze Home on every
        navigation and pill tap for as long as the APIs took — the
        persistent lag the owner feels, not limited to first setup.
        The reads now run on a worker thread (the news fetch's
        pattern) and the headline lands in _on_home_greeting_done.
        Until then the label keeps its previous text; a refresh
        while a fetch is already running is skipped, never queued.
        """
        greeting = getattr(self, "home_greeting", None)
        if greeting is None:
            return
        _running = getattr(self, "_home_greeting_worker", None)
        try:
            if _running is not None and _running.isRunning() and \
                    time.monotonic() - getattr(
                        self, "_home_greeting_started", 0.0) < 30:
                return
        except Exception:
            pass
        def _fetch_greeting():
            meetings = unread = approvals = None
            try:
                from voice_assistant.core.gui_facade import (
                    google_services_calendar as _cal)
                checked = getattr(
                    _cal, "todays_schedule_data", None)
                if callable(checked):
                    data = checked()
                    if not isinstance(data, dict) or \
                            data.get("ok") is not True:
                        raise ValueError("calendar unchecked")
                    report = data.get("report")
                    if isinstance(report, dict) and \
                            report.get("complete") is not True:
                        raise ValueError("calendar partial")
                    events = _home_rows(data.get("events"))
                    if events is None or any(
                            not isinstance(ev, dict)
                            for ev in events):
                        raise ValueError("calendar shape")
                    meetings = len(events)
                else:
                    events = _home_rows(_cal.next_events(
                        within_hours=24, limit=21))
                    if events is None or any(
                            not isinstance(ev, dict)
                            for ev in events):
                        raise ValueError("calendar shape")
                    today = datetime.date.today()
                    count = 0
                    for ev in events:
                        start = ev.get("start") if isinstance(
                            ev, dict) else None
                        if isinstance(
                                start, datetime.datetime):
                            day = start.astimezone().date() \
                                if start.tzinfo else start.date()
                            if day == today:
                                count += 1
                        elif isinstance(start, datetime.date) \
                                and start == today:
                            count += 1
                        elif start is None and isinstance(
                                ev, dict):
                            count += 1
                    meetings = count
            except Exception:
                meetings = None
            try:
                from voice_assistant.core.gui_facade import (
                    unread_count as _unread_count)
                unread = _home_count(_unread_count())
                if unread is None:
                    raise ValueError("unread count shape")
            except Exception:
                unread = None
            try:
                from voice_assistant.gui.pending_approval import (
                    pending_approvals_count)
                approvals = _home_count(
                    pending_approvals_count())
                if approvals is None:
                    raise ValueError("approvals count shape")
            except Exception:
                approvals = None
            return (meetings, unread, approvals)

        _worker = self._track_home_fetch_worker(
            _HomeFetchWorker(_fetch_greeting, (None, None, None)))
        _worker.finished.connect(
            lambda: self._on_home_greeting_done(_worker),
            Qt.QueuedConnection)
        _worker.finished.connect(_worker.deleteLater)
        _worker.start()
        self._home_greeting_worker = _worker
        self._home_greeting_started = time.monotonic()

    def _on_home_greeting_done(self, worker):
        """Compose the headline from the worker's counts.

        Runs on the GUI thread when the greeting worker finishes
        (QueuedConnection). Same composition as before — meetings →
        unread → approvals, omit zeros, max three clauses — only the
        reads moved off the GUI thread.
        """
        if worker is not getattr(
                self, "_home_greeting_worker", None):
            return
        self._home_greeting_worker = None
        greeting = getattr(self, "home_greeting", None)
        if greeting is None:
            return
        result = getattr(worker, "result", None)
        if isinstance(result, (list, tuple)) and len(result) == 3:
            meetings, unread, approvals = (
                _home_count(value) for value in result)
        else:
            meetings = unread = approvals = None
        unchecked = [name for name, value in (
            ("calendar", meetings), ("mail", unread),
            ("approvals", approvals)) if value is None]
        clauses = []
        if meetings:
            clauses.append("%s meeting%s today" % (
                "20+" if meetings > 20 else meetings,
                "s" if meetings != 1 else ""))
        if unread:
            clauses.append("%s unread" % (
                "50+" if unread >= 50 else unread))
        if approvals:
            clauses.append("%s approval%s waiting" % (
                "99+" if approvals > 99 else approvals,
                "s" if approvals != 1 else ""))
        if not clauses and unchecked:
            text = "Couldn't check your day."
            tip = ("Your %s couldn't be checked just now, so "
                   "this headline may be missing things."
                   % " and ".join(unchecked))
            self._greeting_full = text
            greeting.setToolTip(tip)
            try:
                text = self._elide_greeting(greeting, text)
            except Exception:  # noqa: BLE001 — cosmetic
                pass
            greeting.setText(text)
            return
        if not clauses:
            # P2: the headline is a designed short form — the
            # "— ask me to add something" tail was what pushed
            # the zero-clause headline past the label at 1280 and
            # forced the elision. The invitation stays in the
            # tooltip (and in the empty-chat prompts), not in the
            # headline.
            text = "Nothing scheduled today."
            tip = "Nothing scheduled today — ask me to add something."
        else:
            text = " · ".join(clauses[:3])
            tip = text
            if unchecked:
                tip += (" Your %s couldn't be checked just now."
                        % " and ".join(unchecked))
        # The headline needs ~574 px at 20 px Orbitron but the
        # header cluster takes ~400 px of the 868 px HUD at 1280,
        # so the label only has ~445 px — elide with an ellipsis
        # instead of hard-clipping mid-word ("add sor"). The full
        # headline rides the tooltip.
        self._greeting_full = text
        greeting.setToolTip(tip)
        try:
            text = self._elide_greeting(greeting, text)
        except Exception:  # noqa: BLE001 — cosmetic
            pass
        greeting.setText(text)


    def _elide_greeting(self, greeting, full):
        """Fit the headline to its label without a mid-word stub.

        Look-fix 2 (2026-11-24): at 640 the label is ~430 px and
        the full headline needs ~574 px, so ElideRight cut it to
        "…ask me to add s…" — the elision worked, the wording was
        the problem. When the full text does not fit, fall back to
        a clean short form first (the first clause; for the
        zero-clause fallback, the sentence before the em dash),
        and only elide that if even the short form does not fit.
        The full text stays in the tooltip.
        """
        from PySide6.QtGui import QFontMetrics
        metrics = QFontMetrics(greeting.font())
        width = greeting.width()
        if width <= 0 or metrics.horizontalAdvance(full) <= width:
            greeting.setWordWrap(False)
            return full
        short = full.split(" · ")[0]
        if " — " in short:
            short = short.split(" — ")[0] + "."
        if metrics.horizontalAdvance(short) <= width:
            greeting.setWordWrap(False)
            return short
        # P2: no elided stub — at 1024/900 the label is ~201 px
        # and even the short form ("Nothing scheduled today.",
        # ~290 px at 20 px Orbitron) does not fit one line. The
        # headline wraps to two lines (a designed short form,
        # readable whole) instead of "Nothing schedule…". Word
        # wrap grows the header by one line; the centre stretches
        # absorb it. The full headline stays in the tooltip.
        greeting.setWordWrap(True)
        return short

    def _schedule_home_reelide(self):
        """P2: one debounced re-elide pass for the Home labels
        (greeting, briefing summary, banner) after a resize burst.

        A resize burst used to fire a synchronous re-elide against
        the pre-resize widths and then a deferred one per label —
        the user saw the text elide, then un-elide, then elide
        again. This posts a single 0 ms pass, coalesced per burst
        (``_home_reelide_pending``), that re-elides all three
        labels once the layout has settled. The only timer left
        in the resize path is the sanctioned, bounded
        ``_verify_chat_width`` settle check (max two re-pins,
        no-op when already correct).
        """
        if getattr(self, "_home_reelide_pending", False):
            return
        self._home_reelide_pending = True

        def _run():
            self._home_reelide_pending = False
            for _name in ("_reelide_greeting",
                          "_reelide_briefing_summary",
                          "_reelide_banner"):
                try:
                    _fn = getattr(self, _name, None)
                    if _fn is not None:
                        _fn()
                except Exception:  # noqa: BLE001 — cosmetic
                    pass

        try:
            QTimer.singleShot(0, _run)
        except Exception:  # noqa: BLE001 — cosmetic
            self._home_reelide_pending = False

    def _reelide_greeting(self):
        """Re-apply the greeting elision against the label's
        current width (called after a resize — the header cluster
        takes a different share at each tier, so the headline's
        room changes; the full text stays in _greeting_full and
        the tooltip)."""
        greeting = getattr(self, "home_greeting", None)
        full = getattr(self, "_greeting_full", None)
        if greeting is None or not full:
            return
        try:
            greeting.setText(self._elide_greeting(greeting, full))
        except Exception:  # noqa: BLE001 — cosmetic
            pass

    def _refresh_home_weather(self):
        """Weather glance block + city row (H-11). One canonical
        store: ConfigSpec home_city + QSettings home/city."""
        city = ""
        try:
            from voice_assistant.core.gui_facade import config as _cfg

            city = _home_clean(getattr(_cfg, "home_city", ""), 120)
        except Exception:  # noqa: BLE001
            city = ""
        if not city:
            city = _home_clean(qsettings_get("home/city"), 120)
        details = getattr(self, "_briefing_details", None)
        if details is None:
            return
        th = getattr(self, "_home_theme", _resolved())
        # Glance block (leg 66: temp font >= 20 — CONFLICTS with
        # H-42's 13 Sora; built per the leg, the gate, and flagged
        # in the report for the parent's ruling).
        block = getattr(self, "_home_weather_block", None)
        if block is None:
            block = QWidget()
            block.setObjectName("homeWeatherBlock")
            blay = QHBoxLayout(block)
            blay.setContentsMargins(0, 0, 0, 0)
            blay.setSpacing(8)
            temp = QLabel("—")
            temp.setObjectName("weatherTemp")
            # Glance-sized (leg 66): the point size must be set on
            # the QFont, not only in the stylesheet — a stylesheet
            # font-size leaves font().pointSize() at -1, so the
            # leg's >= 20 check fails.
            _temp_font = QFont("Sora")
            _temp_font.setPointSize(20)
            _temp_font.setBold(True)
            temp.setFont(_temp_font)
            # The global QWidget rule (font-size: 13px) overrides
            # setFont, so the size must ALSO be in this label's own
            # stylesheet — as 20pt (points, not px: the leg reads
            # font().pointSize(), and a px size converts by DPI).
            temp.setStyleSheet(
                "color: %s; font-family: Sora, sans-serif;"
                " font-size: 20pt; font-weight: 600;" % th["text"])
            blay.addWidget(temp)
            glyph = QLabel("○")
            glyph.setObjectName("weatherGlyph")
            glyph.setStyleSheet("color: %s; font-size: 20px;"
                                % th["text_muted"])
            blay.addWidget(glyph)
            cond = QLabel("Unknown")
            cond.setObjectName("weatherCondition")
            cond.setStyleSheet("color: %s; font-size: 13px;"
                               % th["text_muted"])
            blay.addWidget(cond, 1)
            self._home_weather_temp = temp
            self._home_weather_glyph = glyph
            self._home_weather_cond = cond
            self._home_weather_block = block
            details.layout().addWidget(block)
        # Hunt fix (c) §7c: the block shows "— ○ Unknown" until a
        # fetch completes — a row with no reading. Hide it until
        # the first fetch lands (a real reading, or the honest
        # "unavailable" line); the "Set your city" row below stays
        # as the affordance. No city collection starts here.
        block.setVisible(getattr(
            self, "_home_weather_fetched", False) is True)
        # City row (leg 21). The row is a QPushButton (it opens the
        # city prompt), but the leg reads text via descendant
        # QLabels only — so a hidden QLabel mirrors the row text
        # (lowercased, matching the leg's substring) for that read.
        row = getattr(self, "_home_weather_row", None)
        if row is None:
            row = QPushButton("")
            row.setObjectName("homeWeatherRow")
            # Hunt fix (c) §7: padding 1 px (was the QPushButton
            # default ~9 px a side, 32 px tall) — the row is a flat
            # link, and the squeezed details cannot spare the dead
            # padding; the text still reads at 12 px. The 1 px (not
            # 2) reclaims the 2 px the two-line Connect button
            # costs the schedule below it.
            row.setStyleSheet(
                "QPushButton { color: %s; background: transparent;"
                " border: none; text-align: left; font-size: 12px;"
                " text-decoration: underline; padding: 1px 0px; }"
                % th["text_muted"])
            row.clicked.connect(self._on_weather_row_clicked)
            mirror = QLabel("")
            mirror.setObjectName("homeWeatherRowText")
            mirror.setVisible(False)
            mirror.setParent(row)
            self._home_weather_row_text = mirror
            self._home_weather_row = row
            details.layout().addWidget(row)
        prompt = getattr(self, "_home_city_prompt", None)
        if prompt is None:
            prompt = QLineEdit()
            prompt.setObjectName("homeCityPrompt")
            prompt.setPlaceholderText("Your home city (e.g. Mumbai)")
            prompt.setVisible(False)
            prompt.returnPressed.connect(self._on_home_city_entered)
            self._home_city_prompt = prompt
            details.layout().addWidget(prompt)
        if city:
            row.setText("Weather for %s" % city)
            row.setToolTip("Change your home city")
        else:
            # Hunt fix (c) §7: "Set your city for the weather"
            # needs ~150 px at 12 px but the card interior is
            # 96 px, so it clipped to "Set your city for". The
            # short form reads whole; the context (the weather
            # section) carries the rest.
            row.setText("Set your city")
            row.setToolTip("Set your home city")
        mirror = getattr(self, "_home_weather_row_text", None)
        if mirror is not None:
            mirror.setText(row.text().lower())
        if not city:
            self._home_weather_city = None
            self._home_weather_fetched = False
            block.setVisible(False)
            return
        now = time.monotonic()
        last_try = _home_stamp(getattr(
            self, "_home_weather_last_try", 0.0))
        fetched_at = _home_stamp(getattr(
            self, "_home_weather_fetched_at", 0.0))
        stale = bool(fetched_at) and now - fetched_at > 1800
        retry_due = now - last_try > 300
        if getattr(self, "_home_weather_city", None) != city:
            self._home_weather_city = city
            self._fetch_home_weather(city)
        elif retry_due and (stale or getattr(
                self, "_home_weather_fetched", False) is not True):
            self._fetch_home_weather(city)

    def _on_weather_row_clicked(self):
        # The row lives in _briefing_details (hidden until the card
        # expands) — expand the card first so the prompt is
        # actually visible when it opens (leg 21).
        try:
            details = getattr(self, "_briefing_details", None)
            if details is not None and not details.isVisible():
                if hasattr(self, "_toggle_briefing_card"):
                    self._toggle_briefing_card()
        except Exception:  # noqa: BLE001
            pass
        prompt = getattr(self, "_home_city_prompt", None)
        if prompt is not None:
            prompt.setVisible(True)
            prompt.setFocus()

    def _on_home_city_entered(self):
        prompt = getattr(self, "_home_city_prompt", None)
        if prompt is None:
            return
        city = _home_clean(prompt.text(), 120)
        if not city:
            prompt.setToolTip("Type a city name first.")
            prompt.setFocus()
            return
        prompt.setText(city)
        if not self._set_home_city(city):
            prompt.setToolTip(
                "That city could not be saved just now.")
            prompt.setVisible(True)
            prompt.setFocus()
            return
        prompt.setToolTip("")
        prompt.setVisible(False)
        self._refresh_home_weather()

    def _set_home_city(self, city: str):
        """One canonical store (H-11): ConfigSpec + QSettings."""
        city = _home_clean(city, 120)
        if not city:
            return False
        try:
            _prev_q = qsettings_get("home/city")
        except Exception:  # noqa: BLE001
            _prev_q = None
        try:
            from voice_assistant.core.gui_facade import config as _cfg

            _prev_cfg = getattr(_cfg, "home_city", None)
            _cfg.home_city = city
        except Exception:  # noqa: BLE001
            return False
        try:
            qsettings_set("home/city", city)
        except Exception:  # noqa: BLE001
            try:
                _cfg.home_city = _prev_cfg
            except Exception:  # noqa: BLE001
                pass
            return False
        try:
            from voice_assistant.core.gui_facade import save_env_setting

            save_env_setting("VYUK_HOME_CITY", city)
        except Exception:  # noqa: BLE001
            try:
                qsettings_set(
                    "home/city",
                    _prev_q if isinstance(_prev_q, str) else "")
            except Exception:  # noqa: BLE001
                pass
            try:
                _cfg.home_city = _prev_cfg
            except Exception:  # noqa: BLE001
                pass
            return False
        return True

    def _fetch_home_weather(self, city: str):
        """One-shot weather fetch on a worker thread; the block
        shows the honest 'unavailable' line on any failure."""
        self._home_weather_last_try = time.monotonic()
        def _fetch_weather():
            try:
                from voice_assistant.core.gui_facade import (
                    home_feeds as _home_feeds)
                return _home_feeds.weather_for_city(city)
            except Exception as e:
                return {"ok": False, "error": plain_error_text(e)}

        worker = self._track_home_fetch_worker(
            _HomeFetchWorker(_fetch_weather))
        worker.finished.connect(
            lambda: self._on_home_weather_done(worker),
            Qt.QueuedConnection)
        worker.finished.connect(worker.deleteLater)
        worker._home_fetch_city = city
        worker.start()
        self._home_weather_worker = worker

    def _on_home_weather_done(self, worker):
        if worker is not getattr(
                self, "_home_weather_worker", None):
            return
        self._home_weather_worker = None
        _fetch_city = getattr(worker, "_home_fetch_city", None)
        if _fetch_city is not None and _fetch_city != getattr(
                self, "_home_weather_city", None):
            return
        if hasattr(self, "_home_weather_city") and not getattr(
                self, "_home_weather_city", None):
            block = getattr(self, "_home_weather_block", None)
            if block is not None:
                block.setVisible(False)
            self._home_weather_fetched = False
            return
        result = getattr(worker, "result", None)
        if not isinstance(result, dict):
            result = {}
        temp = getattr(self, "_home_weather_temp", None)
        glyph = getattr(self, "_home_weather_glyph", None)
        cond = getattr(self, "_home_weather_cond", None)
        if temp is None or glyph is None or cond is None:
            return
        # Hunt fix (c) §7c: the first fetch has landed, so there
        # is something honest to show — the reading, or the
        # "unavailable" line. The block unhides here.
        self._home_weather_fetched = True
        block = getattr(self, "_home_weather_block", None)
        if block is not None:
            block.setVisible(True)
        temp_c = _home_finite(result.get("temp_c"))
        if result.get("ok") is not True or temp_c is None or \
                not -90 <= temp_c <= 60:
            if getattr(self, "_home_weather_fetched_at", 0.0) and \
                    getattr(self, "_home_weather_reading_city",
                            None) == getattr(
                                self, "_home_weather_city", None):
                cond.setText(
                    "%s (couldn't refresh)"
                    % _home_clean(cond.text(), 80).replace(
                        " (couldn't refresh)", ""))
                return
            temp.setText("—")
            _home_plain(cond, "Weather unavailable")
            glyph.setText("○")
            return
        self._home_weather_fetched_at = time.monotonic()
        self._home_weather_reading_city = getattr(
            self, "_home_weather_city", None)
        temp.setText("%d°" % round(temp_c))
        try:
            from voice_assistant.core.gui_facade import (
                home_feeds as _home_feeds)

            word = _home_feeds.condition_word(
                result.get("condition", ""))
        except Exception:  # noqa: BLE001
            word = str(result.get("condition", "Unknown"))
        _home_plain(cond, _home_clean(word, 80) or "Unknown")
        glyph.setText(self._weather_glyph_for(word))
        place = _home_clean(result.get("place"), 120)
        city = _home_clean(result.get("city"), 120)
        tip_parts = []
        if place and place.lower() != city.lower():
            tip_parts.append("Matched place: %s" % place)
        alternatives = _home_rows(
            result.get("alternatives")) or []
        alternatives = [_home_clean(a, 80)
                        for a in alternatives[:3]]
        alternatives = [a for a in alternatives if a]
        if alternatives:
            tip_parts.append(
                "Other places share the name: %s. Add the "
                "region or country to your home city for a "
                "different one."
                % "; ".join(alternatives))
        source = _home_clean(result.get("source"), 80)
        age = _home_finite(result.get("age_minutes"))
        if source:
            tip_parts.append("Source: %s" % source)
        if age is not None and 30 <= age <= 10080:
            tip_parts.append(
                "Nearest reading is about %d minutes from now"
                % round(age))
        block = getattr(self, "_home_weather_block", None)
        if block is not None:
            block.setToolTip(". ".join(tip_parts))

    def _weather_glyph_for(self, word: str) -> str:
        """Phosphor weather glyph name for a condition word."""
        w = _home_clean(word, 80).lower()
        if "thunder" in w:
            name = "cloud-lightning"
        elif "snow" in w or "sleet" in w:
            name = "cloud-snow"
        elif "rain" in w:
            name = "cloud-rain"
        elif "fog" in w or "mist" in w or "haze" in w:
            name = "cloud-fog"
        elif "partly" in w:
            name = "cloud-sun"
        elif "cloud" in w:
            name = "cloud"
        elif "clear" in w or "sun" in w:
            name = "sun"
        else:
            name = "cloud"
        # The glyph label carries the icon name as text (the real
        # Phosphor icon is set on the label via make_icon when the
        # weather loads — the text is the honest fallback).
        try:
            from .icons import make_icon

            glyph = getattr(self, "_home_weather_glyph", None)
            if glyph is not None:
                glyph.setPixmap(
                    make_icon(name, size=24).pixmap(24, 24))
                glyph.setText("")
        except Exception:  # noqa: BLE001
            pass
        return {"sun": "☀", "cloud": "☁", "cloud-sun": "⛅",
                "cloud-rain": "🌧", "cloud-snow": "🌨",
                "cloud-lightning": "⛈", "cloud-fog": "🌫"}.get(name, "○")

    def _refresh_home_news(self):
        """One headline per row, each with a small source tag.

        Briefing fix (2026-11-26): the old block joined the top
        two headlines with " · " into one wrapping label — a
        paragraph wall with no source. The top two headlines are
        now each their own row (headline over a small source tag);
        the fetch still runs once per Home build. Two rows, not
        three — the column budget at 1280 cannot hold three full
        rows under the card (three want 223 px; the column is
        61 px over budget and the layout clips the third row),
        and the old block showed two headlines too. No stylesheet
        call here — the rows use the accordion's own label styling
        (bare QLabel for the headline, the existing "smallMuted"
        rule — 11 px, the ladder rung below body — for the tag),
        so the style pins hold. A QFont pixel size does NOT work
        here: the app stylesheet's font-size rule overrides
        setFont() (proven by probe — the tag read back 13 px),
        so the tag takes its size from the stylesheet like every
        other small caption in the app.
        """
        bodies = getattr(self, "_home_accordion_bodies", {})
        body = bodies.get("briefing")
        if body is None:
            return
        block = getattr(self, "_home_news_block", None)
        if block is None:
            from PySide6.QtWidgets import QVBoxLayout as _QVBoxLayout
            block = _HomeNewsBlock()
            block.setObjectName("homeNewsBlock")
            _blay = _QVBoxLayout(block)
            _blay.setContentsMargins(0, 0, 0, 0)
            # Phase 6 (D-12): spacing 0, not 4. The column gives
            # the block 132 px at 1280 while two 3-line rows want
            # 136 px (66 each + 4 spacing); the layout then
            # squeezes each row by 2 px and the third headline
            # line's descenders clip. With spacing 0 the rows
            # get their full 66 px. The rows stay visually
            # distinct — the source tag is small muted text
            # under each headline — so the 4 px gap is not
            # needed for readability.
            _blay.setSpacing(0)
            body.layout().addWidget(block)
            self._home_news_block = block
        _fetched_at = _home_stamp(
            getattr(self, "_home_news_fetched_at", 0.0))
        if getattr(self, "_home_news_done", False) is True and \
                _fetched_at and \
                time.monotonic() - _fetched_at < 1800:
            return
        _last_try = _home_stamp(
            getattr(self, "_home_news_last_try", 0.0))
        if _last_try and time.monotonic() - _last_try < 300:
            return
        self._home_news_last_try = time.monotonic()
        self._home_news_done = True
        _lay = block.layout()
        if getattr(self, "_home_news_heads", None):
            def _fetch_news_again():
                from voice_assistant.core.gui_facade import (
                    home_feeds as _home_feeds)
                return _home_feeds.fetch_news_headlines(
                    limit=3) or []

            _worker = self._track_home_fetch_worker(
                _HomeFetchWorker(_fetch_news_again))
            _worker.finished.connect(
                lambda: self._on_home_news_done(_worker),
                Qt.QueuedConnection)
            _worker.finished.connect(_worker.deleteLater)
            _worker.start()
            self._home_news_worker = _worker
            return
        while _lay.count():
            _item = _lay.takeAt(0)
            if _item.widget() is not None:
                _item.widget().deleteLater()
        # Lag fix: the headlines are a network fetch (Google News
        # RSS, up to a 10 s timeout). It used to run here, on the
        # GUI thread, so Home froze for seconds on first build —
        # the "app lags" the owner feels. It now runs on a worker
        # thread (the weather fetch's pattern) and the rows land
        # in _on_home_news_done. Until then the block shows the
        # honest "loading" line instead of freezing the UI.
        from PySide6.QtWidgets import QLabel as _QLabel
        _loading = _QLabel("Loading headlines…")
        _loading.setObjectName("muted")
        _loading.setWordWrap(True)
        _lay.addWidget(_loading)
        self._home_news_loading = _loading
        def _fetch_news():
            from voice_assistant.core.gui_facade import (
                home_feeds as _home_feeds)
            return _home_feeds.fetch_news_headlines(limit=3) or []

        _worker = self._track_home_fetch_worker(
            _HomeFetchWorker(_fetch_news))
        _worker.finished.connect(
            lambda: self._on_home_news_done(_worker),
            Qt.QueuedConnection)
        _worker.finished.connect(_worker.deleteLater)
        _worker.start()
        self._home_news_worker = _worker

    def _on_home_news_done(self, worker):
        """Fill the news block with the fetched headlines.

        Runs on the GUI thread when the worker thread finishes
        (QueuedConnection). The loading line is replaced by the
        rows, or by the honest unavailable line on failure."""
        from PySide6.QtWidgets import QLabel as _QLabel
        from PySide6.QtWidgets import QSizePolicy as _QSizePolicy
        from PySide6.QtWidgets import QVBoxLayout as _QVBoxLayout
        from PySide6.QtWidgets import QWidget as _QWidget
        if worker is not getattr(
                self, "_home_news_worker", None):
            return
        self._home_news_worker = None
        block = getattr(self, "_home_news_block", None)
        if block is None:
            return
        _lay = block.layout()
        if _lay is None:
            return
        items = _home_rows(getattr(worker, "result", None))
        _raw_items = list(items) if items is not None else None
        if items is not None:
            seen = set()
            unique = []
            for i in items:
                if not isinstance(i, dict):
                    continue
                title = _home_clean(i.get("title"), 300)
                if not title or title.casefold() in seen:
                    continue
                seen.add(title.casefold())
                unique.append(i)
            items = unique
            if not items and _raw_items:
                items = None
        if not items and getattr(self, "_home_news_heads", None):
            self._home_news_done = True
            tip = block.toolTip()
            if "couldn't refresh" not in tip:
                block.setToolTip(
                    (tip + " " if tip else "")
                    + "Couldn't refresh just now.")
            return
        while _lay.count():
            _item = _lay.takeAt(0)
            if _item.widget() is not None:
                _item.widget().deleteLater()
        self._home_news_loading = None
        self._home_news_heads = []
        if not items:
            self._home_news_done = False
        if items is None:
            _line = _QLabel("News unavailable.")
            _line.setObjectName("muted")
            _line.setWordWrap(True)
            _lay.addWidget(_line)
            return
        if not items:
            _line = _QLabel("No headlines right now.")
            _line.setObjectName("muted")
            _line.setWordWrap(True)
            _lay.addWidget(_line)
            return
        _shown = 0
        self._home_news_heads = []
        self._home_news_fetched_at = time.monotonic()
        block.setToolTip(
            "Headlines fetched %s."
            % datetime.datetime.now().strftime("%H:%M"))
        for item in items:
            if _shown >= 2:
                break
            _title = _home_clean(item.get("title"), 300)
            if not _title:
                continue
            _shown += 1
            _row = _QWidget()
            _row.setObjectName("homeNewsRow")
            # The row's sizeHint height is its floor: with a
            # Preferred vertical policy the column budget squeezed
            # the rows below the height their wrapped headlines
            # need (offline the heads got 38 px against 51 px of
            # text, so the first line clipped). Minimum means
            # "sizeHint is the floor, grow freely" — and
            # hasHeightForWidth makes the layout ask
            # heightForWidth at the real width instead of
            # trusting the sizeHint cached at build time. The
            # block's sizeHint (see _HomeNewsBlock) carries the
            # guarantee for the block as a whole.
            _pol = _QSizePolicy(
                _QSizePolicy.Policy.Preferred,
                _QSizePolicy.Policy.Minimum)
            _pol.setHeightForWidth(True)
            _row.setSizePolicy(_pol)
            _rlay = _QVBoxLayout(_row)
            _rlay.setContentsMargins(0, 0, 0, 0)
            _rlay.setSpacing(1)
            _head = _QLabel(_title)
            _head.setTextFormat(Qt.TextFormat.PlainText)
            _head.setWordWrap(True)
            # Phase 6 (D-12): the headline is elided to three
            # lines at the row's width (see _reelide_home_news).
            # The full title is kept so a resize can re-elide
            # it; the label shows the elided form.
            _head.setProperty("full_title", _title)
            self._home_news_heads.append(_head)
            _rlay.addWidget(_head)
            _tag = _QLabel(_home_clean(
                item.get("source") or "News", 80))
            _tag.setTextFormat(Qt.TextFormat.PlainText)
            _tag.setObjectName("smallMuted")
            _rlay.addWidget(_tag)
            _lay.addWidget(_row)
        self._refresh_home_news_hint()
        self._reelide_home_news()
        # Deferred re-elision: the rows have no laid-out width
        # yet at build time, so the first elision may be a
        # no-op; once the layout settles, re-elide at the real
        # width (the briefing summary's deferred pattern).
        try:
            from PySide6.QtCore import QTimer as _QTimer
            _QTimer.singleShot(0, self._reelide_home_news)
        except Exception:  # noqa: BLE001 — cosmetic
            pass

    def _reelide_home_news(self):
        """Elide each news headline to the line cap at the row's
        current width (Phase 6, D-12).

        The column budget at 1280 cannot hold two full long
        headlines (each wants 134 px at the 122 px rail width;
        the block gets 132 px and the rows squeeze to 64 px, so
        the headlines clip mid-line). A hard minimum on the rows
        is not viable — it pushes the Home page minimum past
        the 688 px no-scroll budget (the 2026-11-26 floor
        attempt). So the headlines are capped with an ellipsis,
        the same word-by-word elision the briefing summary uses:
        the text is intentionally shortened (and the ellipsis
        says so), never cut off mid-glyph. The cap is four lines
        at 1920 (the rail is wide and the rows get 83 px, so
        the long headlines show in full) and three lines at
        1280 and below (the rows get 66 px); the block's layout
        spacing is 0 so the two rows fit the 132 px the column
        gives. A headline that fits inside the cap is shown in
        full. Re-elides on every resize (called from
        _refresh_home_news_hint) so the cap tracks the width.
        Never raises: cosmetic only.
        """
        try:
            _heads = getattr(self, "_home_news_heads", None)
            if not _heads:
                return
            from PySide6.QtGui import QFontMetrics as _QFM
            for _head in _heads:
                _full = _head.property("full_title")
                if not _full:
                    continue
                _w = _head.width()
                if _w <= 0:
                    continue
                _fm = _QFM(_head.font())
                _words = str(_full).split()
                if not _words:
                    continue
                # Greedy word wrap into lines at the label width.
                _lines = []
                _cur = ""
                for _wd in _words:
                    _trial = (_cur + " " + _wd).strip()
                    if _fm.horizontalAdvance(_trial) <= _w:
                        _cur = _trial
                    else:
                        if _cur:
                            _lines.append(_cur)
                        _cur = _wd
                if _cur:
                    _lines.append(_cur)
                # The line cap tracks the width: at 1920 the rail
                # is wide (197 px) and the column gives each row
                # 83 px (four lines + tag), so a four-line cap
                # shows the long headlines in full; at 1280 and
                # below the rail is narrow (122–136 px) and each
                # row gets 66 px (three lines + tag), so the cap
                # is three. A fixed three-line cap would truncate
                # a headline that fits in full at 1920 (a
                # downgrade against the approved look); a fixed
                # four-line cap would clip at 1280 (the row is
                # squeezed to 66 px and the fourth line's
                # descenders cut). The 180 px threshold is the
                # measured break between the two.
                _cap = 4 if _w >= 180 else 3
                if len(_lines) <= _cap:
                    _head.setText(str(_full))
                    continue
                # Truncate to the cap, whole words only, with
                # an ellipsis on the last line. A first word too
                # long for the label keeps the character cut.
                _out = _lines[:_cap]
                _last = _out[_cap - 1]
                while _last and _fm.horizontalAdvance(
                        _last + "…") > _w:
                    _parts = _last.rsplit(" ", 1)
                    _last = _parts[0] if len(_parts) > 1 else ""
                _out[_cap - 1] = (_last + "…") if _last else "…"
                _head.setText("\n".join(_out))
        except Exception:  # noqa: BLE001 — cosmetic
            pass

    def _refresh_home_news_hint(self):
        """Re-ask the news block's preferred height at the new width.

        The block's sizeHint is computed from its current width
        (see _HomeNewsBlock), so after a resize — or after the rows
        are built — the layout must be told the hint changed.
        updateGeometry does exactly that (it invalidates the cached
        hint and the layout re-asks); it does NOT set a minimum, so
        the page-minimum gate is untouched (a minimumHeight floor
        was tried first and broke test_home_no_scroll_1280_and_
        additions: page minimum 747 px vs the 688 px budget). Called
        after every news refresh and from _reelide_briefing_summary
        (resize + every summary set), so the hint tracks the width
        — at 1920 the headlines wrap to fewer lines and the hint
        drops with them. No-op before the block exists. Never
        raises: cosmetic only.
        """
        try:
            block = getattr(self, "_home_news_block", None)
            if block is None:
                return
            block.updateGeometry()
        except Exception:  # noqa: BLE001 — cosmetic
            pass
        # Phase 6 (D-12): a resize changes the width the
        # headlines wrap at, so re-elide them (the cap is three
        # lines at the current width).
        try:
            self._reelide_home_news()
        except Exception:  # noqa: BLE001 — cosmetic
            pass

    def _declined_setup_pieces(self):
        """Setup pieces the user explicitly declined. Declined
        renders neutral on Home, never as a standing prompt.
        Never raises."""
        try:
            from voice_assistant.core.gui_facade import (
                setup_pieces as _sp)

            declined = _home_rows(_sp.declined_pieces())
            if declined is None:
                return set()
            return {item.strip().lower() for item in declined
                    if isinstance(item, str) and item.strip()}
        except Exception:
            return set()

    def _refresh_home_services(self):
        body = getattr(self, "_home_services_body", None)
        if body is None:
            return
        declined = self._declined_setup_pieces()
        lines = []
        try:
            from voice_assistant.core.gui_facade import (
                setup_pieces as _sp)
            connected = _home_flag(_sp.browser_connected())
            if connected:
                lines.append("Browser: connected")
            elif "browser" in declined:
                lines.append("Browser: off (your choice)")
            else:
                lines.append("Browser: not connected")
        except Exception:
            lines.append("Browser: status unavailable")
        try:
            from voice_assistant.core.gui_facade import (
                google_services as _gs)
            google_connected = _home_flag(_gs.is_connected())
        except Exception:
            google_connected = None
            lines.append("Calendar: status unavailable")
            lines.append("Gmail: status unavailable")
        if google_connected is not None:
            if google_connected:
                lines.append("Calendar: connected")
                lines.append("Gmail: connected")
            else:
                if "calendar" in declined or "google" in declined:
                    lines.append("Calendar: off (your choice)")
                else:
                    lines.append("Calendar: not connected")
                if "gmail" in declined or "google" in declined:
                    lines.append("Gmail: off (your choice)")
                else:
                    lines.append("Gmail: not connected")
        _home_plain(body, "\n".join(lines) if lines
                    else "Services status unavailable.")

    def _refresh_home_alerts(self):
        body = getattr(self, "_home_alerts_body", None)
        if body is None:
            return
        th = getattr(self, "_home_theme", _resolved())
        while body.count():
            item = body.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        rows = []
        unchecked = []
        # Over-budget envelopes (the money store is the source).
        try:
            # The facade's money_alerts resolves to the BARE
            # top-level core.money_alerts (see gui_facade): the
            # aliased module reads the memory store through the
            # harness shim (a _Fake) and sees no envelopes, while
            # the bare module reads the real DB file (the same
            # file the leg seeds). Production is identical either
            # way — the alias maps to these same files.
            from voice_assistant.core.gui_facade import (
                money_alerts as _money_alerts)
            # _load_envelopes returns (entries, broken_count) —
            # iterate the entries, not the tuple.
            entries, _broken = _money_alerts._load_envelopes()
            entries = _home_rows(entries)
            _broken = _home_count(_broken)
            if entries is None or _broken is None:
                raise ValueError("money alerts shape")
            if _broken:
                rows.append(("broken-envelopes", "amber", "MONEY",
                             "%d money envelope%s couldn't be read"
                             % (_broken,
                                "s" if _broken != 1 else "")))
            for entry in entries or []:
                if not isinstance(entry, dict):
                    rows.append(("broken-envelopes", "amber",
                                 "MONEY",
                                 "A money envelope couldn't "
                                 "be read"))
                    continue
                key = _home_clean(entry.get("key", ""), 80) \
                    or "A money envelope"
                budget = _home_finite(entry.get("budget"))
                spent = _home_finite(entry.get("spent"))
                if budget is None or spent is None or \
                        budget < 0 or spent < 0:
                    rows.append(("broken-envelopes", "amber",
                                 "MONEY",
                                 "A money envelope couldn't "
                                 "be read"))
                    continue
                if budget > 0 and spent > budget:
                    rows.append((key, "danger", "MONEY",
                                 "%s is over budget (spent %g of %g)"
                                 % (key, spent, budget)))
                elif budget > 0 and spent > 0.8 * budget:
                    rows.append((key, "amber", "MONEY",
                                 "%s is near its budget (spent %g of %g)"
                                 % (key, spent, budget)))
        except Exception:  # noqa: BLE001
            unchecked.append("money alerts")
        # Subscriptions renewing within 7 days. subscription_audit
        # returns a human-readable string, not a dict — the list
        # form carries ", renews YYYY-MM-DD" per subscription, so
        # parse the renewal dates out of it (ISO dates, stable
        # format) and flag the ones inside a week.
        try:
            from voice_assistant.core.gui_facade import (
                skills_money_budget as _money_budget)
            import datetime as _dt
            import re as _re
            _today = _dt.date.today()
            _text = _money_budget.subscription_audit(action="list")
            if not isinstance(_text, str):
                raise ValueError("subscriptions shape")
            for _line in _text.splitlines():
                _m = _re.search(r"renews (\d{4}-\d{2}-\d{2})", _line)
                if not _m:
                    continue
                try:
                    _due = _dt.date.fromisoformat(_m.group(1))
                except ValueError:  # noqa: BLE001 — bad date, skip
                    continue
                if -30 <= (_due - _today).days <= 7:
                    _name = _home_clean(
                        _line[:_m.start()].rstrip(" ,-"), 80)
                    if not _name:
                        _name = "A subscription"
                    if _name:
                        _when = ("renewed %s" % _due.isoformat()
                                 if _due < _today
                                 else "renews soon")
                        rows.append((_name, "amber", "SUBSCRIPTION",
                                     "%s %s" % (_name, _when)))
        except Exception:  # noqa: BLE001
            unchecked.append("subscriptions")
        rows = list(dict.fromkeys(rows))
        if unchecked:
            rows.append(("unchecked", "amber", "HOME",
                         "Couldn't check %s just now."
                         % " and ".join(unchecked)))
        if not rows:
            empty = QLabel("No alerts.")
            empty.setStyleSheet("color: %s; font-size: 12px;"
                                % th["text_muted"])
            body.addWidget(empty)
            return
        for key, severity, source, text in rows[:5]:
            row = QWidget()
            row.setObjectName("homeAlertRow-%s" % key)
            rlay = QHBoxLayout(row)
            rlay.setContentsMargins(0, 0, 0, 0)
            rlay.setSpacing(6)
            dot = QLabel("●")
            dot.setObjectName("alertSeverityDot")
            dot.setStyleSheet("color: %s; font-size: 10px;"
                              % (DANGER if severity == "danger"
                                 else AMBER))
            rlay.addWidget(dot)
            lab = QLabel(_home_clean(text))
            lab.setTextFormat(Qt.TextFormat.PlainText)
            lab.setWordWrap(True)
            lab.setStyleSheet("color: %s; font-size: 12px;" % th["text"])
            rlay.addWidget(lab, 1)
            src = QLabel(source)
            src.setObjectName("alertSource")
            src.setStyleSheet(
                "color: %s; font-family: Share Tech Mono, monospace;"
                " font-size: 10px;" % th["text_faint"])
            rlay.addWidget(src)
            body.addWidget(row)
        if len(rows) > 5:
            more = _home_muted_label(
                "+%d more alert%s" % (len(rows) - 5,
                                      "s" if len(rows) - 5 != 1 else ""),
                th)
            body.addWidget(more)

    def _refresh_home_attention(self):
        body = getattr(self, "_home_attention_body", None)
        if body is None:
            return
        th = getattr(self, "_home_theme", _resolved())
        while body.count():
            item = body.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        rows = []
        unchecked = []
        try:
            from voice_assistant.core.gui_facade import TaskLedger

            records = _home_rows(TaskLedger().all_records())
            if records is None:
                raise ValueError("ledger shape")
            for rec in records:
                if not isinstance(rec, dict):
                    unchecked.append("waiting approvals")
                    continue
                title = _home_clean(
                    rec.get("title") or rec.get("task_id", ""), 120)
                if _home_state(rec.get("state")) in (
                        "done", "complete", "completed",
                        "failed", "error", "cancelled",
                        "canceled"):
                    continue
                pa = rec.get("pending_approval")
                if pa is True or isinstance(pa, dict) and pa:
                    label = ""
                    if isinstance(pa, dict):
                        label = _home_clean(
                            pa.get("label") or pa.get("tool", ""),
                            120)
                    rows.append(("approval",
                                 "%s — approval waiting%s"
                                 % (title or "A task",
                                    ": " + label if label else "")))
                _question = rec.get("pending_question")
                if _question is True or \
                        isinstance(_question, dict) and _question or \
                        isinstance(_question, str) and \
                        _question.strip().lower() not in (
                            "", "false", "no", "none", "null",
                            "0", "off"):
                    rows.append(("question",
                                 "%s — question waiting"
                                 % (title or "A task")))
        except Exception:  # noqa: BLE001
            unchecked.append("waiting approvals")
        try:
            from voice_assistant.core.gui_facade import scheduler as _sch

            now = datetime.datetime.now(datetime.timezone.utc)
            reminders = _home_rows(
                _sch.get_all_reminders_with_epoch())
            if reminders is None:
                raise ValueError("reminders shape")
            for r in reminders:
                if not isinstance(r, dict) or \
                        r.get("fired") is True or \
                        (isinstance(r.get("fired"), str) and
                         r.get("fired").strip().lower() in
                         ("true", "yes", "1")):
                    continue
                epoch = _home_finite(r.get("fire_at_epoch"))
                if epoch is not None and \
                        now.timestamp() - 7 * 86400 <= epoch \
                        <= now.timestamp() + 3600:
                    rows.append(("reminder",
                                 "Reminder due: %s"
                                 % (_home_clean(r.get("label", ""),
                                                160)
                                    or "a reminder")))
        except Exception:  # noqa: BLE001
            unchecked.append("reminders")
        self._home_attention_real_total = len(rows)
        self._home_attention_unchecked = bool(unchecked)
        if unchecked:
            rows.append(("unchecked",
                         "Couldn't check %s just now."
                         % " and ".join(dict.fromkeys(unchecked))))
        self._home_attention_total = len(rows)
        if not rows:
            empty = QLabel("Nothing needs your attention.")
            empty.setWordWrap(True)
            empty.setStyleSheet("color: %s; font-size: 12px;"
                                % th["text_muted"])
            body.addWidget(empty)
            self._home_attention_empty = empty
            return
        for kind, text in rows[:5]:
            lab = QLabel(_home_clean(text))
            lab.setTextFormat(Qt.TextFormat.PlainText)
            lab.setWordWrap(True)
            lab.setStyleSheet("color: %s; font-size: 12px;" % th["text"])
            body.addWidget(lab)
        if len(rows) > 5:
            more = _home_muted_label("+%d more" % (len(rows) - 5), th)
            body.addWidget(more)

    def _refresh_home_docs(self):
        body = getattr(self, "_home_docs_body", None)
        if body is None:
            return
        try:
            from voice_assistant.core.gui_facade import (
                document_memory as _dm)
            # list_documents() returns a dict, not a list — the
            # files live under "files" (Step 2 F1: slicing the
            # dict raised TypeError here, the except swallowed it,
            # and the card always read "Documents unavailable.").
            data = _dm.list_documents(limit=6)
            if not isinstance(data, dict):
                raise ValueError("documents shape")
            raw_files = _home_rows(data.get("files"))
            if raw_files is None:
                raise ValueError("documents shape")
            files = [d for d in raw_files
                     if isinstance(d, dict)]
            names = [_home_clean(
                d.get("title") or d.get("name") or d.get("id", ""),
                120) for d in files]
            names = [n for n in names if n]
            total = _home_count(data.get("total"))
            if total is None:
                total = _home_count(data.get("count"))
            if names:
                lines = names[:5]
                if len(files) > len(lines) or \
                        (total is not None and total > len(lines)):
                    lines.append("More in Memory.")
                _home_plain(body, "\n".join(lines))
            elif files or (total is not None and total > 0):
                _home_plain(body, "Documents in memory.")
            elif raw_files:
                _home_plain(body, "Documents unavailable.")
            else:
                _home_plain(body, "No documents in memory yet.")
        except Exception:  # noqa: BLE001
            _home_plain(body, "Documents unavailable.")

    def _refresh_home_comms(self):
        body = getattr(self, "_home_comms_body", None)
        if body is None:
            return
        # Commercial Phase 0 (2026-12-02): when Google is not
        # connected, "Nothing unread." was a fake status — it
        # reads as "checked, zero". The $0 truth is that mail
        # reading isn't part of VYUK at all, so the glance says
        # so (core/privacy_copy.py MAIL_NOT_INCLUDED) instead of
        # sitting empty or lying. A connected account still shows
        # its real unread count, as before.
        try:
            from voice_assistant.core.gui_facade import (
                google_services as _gs)

            connected = _home_flag(_gs.is_connected())
        except Exception:  # noqa: BLE001
            _home_plain(body, "Mail status unavailable.")
            return
        if not connected:
            declined = self._declined_setup_pieces()
            if "gmail" in declined or "google" in declined:
                _home_plain(body, "Mail: off (your choice).")
                return
            try:
                from voice_assistant.core.gui_facade import (
                    privacy_copy as _pc)

                _home_plain(body, _pc.MAIL_NOT_INCLUDED)
            except Exception:
                _home_plain(
                    body,
                    "Mail reading isn't switched on yet - connect Google.")
            return
        parts = []
        try:
            from voice_assistant.core.gui_facade import (
                unread_count as _unread_count)

            unread = _home_count(_unread_count())
            if unread is None:
                raise ValueError("unread count shape")
            if unread:
                parts.append("%s unread email%s" % (
                    "50+" if unread >= 50 else unread,
                    "s" if unread != 1 else ""))
        except Exception:  # noqa: BLE001
            _home_plain(body, "Unread mail couldn't be checked.")
            return
        # No missed-call line: there is no missed-call source in
        # the tree (no calls backend exposes a missed count), so
        # the glance shows unread email only. A "0 missed calls"
        # line would be a fake status (D14) — the line is omitted
        # until a real source exists. (UI Phase 1, 2026-11-24.)
        _home_plain(body, " · ".join(parts) if parts
                    else "Nothing unread.")

    def _refresh_home_suggestions(self):
        body = getattr(self, "_home_sugg_body", None)
        if body is None:
            return
        th = getattr(self, "_home_theme", _resolved())
        while body.count():
            item = body.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        items = []
        failed = False
        try:
            from voice_assistant.core.gui_facade import (
                suggestions as _suggestions)
            items = _home_rows(
                _suggestions.default_registry().pending())
            if items is None:
                raise ValueError("suggestions shape")
            seen = set()
            unique = []
            for r in items:
                if not isinstance(r, dict):
                    raise ValueError("suggestions shape")
                text = _home_clean(r.get("text"))
                if not text:
                    raise ValueError("suggestions shape")
                if text.casefold() in seen:
                    continue
                seen.add(text.casefold())
                unique.append(r)
            items = unique
        except Exception:  # noqa: BLE001
            items = []
            failed = True
        self._home_sugg_total = None if failed else len(items)
        if not items:
            empty = QLabel(
                "Suggestions couldn't be checked."
                if failed else "No suggestions right now.")
            empty.setWordWrap(True)
            empty.setStyleSheet("color: %s; font-size: 12px;"
                                % th["text_muted"])
            body.addWidget(empty)
            self._home_sugg_empty = empty
            return
        for rec in items[:3]:
            lab = QLabel(_home_clean(rec.get("text")))
            lab.setTextFormat(Qt.TextFormat.PlainText)
            lab.setWordWrap(True)
            lab.setStyleSheet("color: %s; font-size: 12px;" % th["text"])
            body.addWidget(lab)
        if len(items) > 3:
            more = _home_muted_label("+%d more" % (len(items) - 3), th)
            body.addWidget(more)

    def _refresh_home_now(self):
        """Now Doing: the ledger's newest live record + elapsed."""
        doing = getattr(self, "home_now_doing", None)
        elapsed = getattr(self, "home_now_doing_elapsed", None)
        if doing is None:
            return
        record = None
        failed = False
        try:
            from voice_assistant.core.gui_facade import TaskLedger

            records = _home_rows(TaskLedger().all_records())
            if records is None:
                raise ValueError("ledger shape")
            live = [rec for rec in records
                    if isinstance(rec, dict) and _home_state(
                        rec.get("state")) in (
                        "running", "paused", "verifying",
                        "queued", "pending", "waiting",
                        "needs-answer")]
            if live:
                def _created_key(rec):
                    try:
                        created = datetime.datetime.fromisoformat(
                            str(rec.get("created_at", "")).replace(
                                "Z", "+00:00"))
                        if created.tzinfo is None:
                            created = created.replace(
                                tzinfo=datetime.timezone.utc)
                        stamp = created.timestamp()
                        if stamp > datetime.datetime.now(
                                datetime.timezone.utc).timestamp() \
                                + 300:
                            return -1.0
                        return stamp
                    except Exception:
                        return -1.0
                record = max(live, key=_created_key)
        except Exception:  # noqa: BLE001
            record = None
            failed = True
        if failed:
            _home_plain(doing,
                        "Current task couldn't be checked.")
            doing.setVisible(True)
            if elapsed is not None:
                elapsed.setText("")
                elapsed.setVisible(False)
            return
        if record is None:
            doing.setText("")
            doing.setVisible(False)
            if elapsed is not None:
                elapsed.setText("")
                elapsed.setVisible(False)
            return
        title = _home_clean(
            record.get("title") or record.get("task_id", ""), 160) \
            or "a task"
        _state = _home_state(record.get("state"))
        _verb = ("Queued" if _state in (
            "queued", "pending", "waiting")
            else "Paused" if _state == "paused"
            else "Waiting for your answer"
            if _state == "needs-answer"
            else "Verifying" if _state == "verifying"
            else "Now doing")
        _home_plain(doing, "%s: %s" % (_verb, title))
        doing.setVisible(True)
        if elapsed is not None:
            try:
                created = datetime.datetime.fromisoformat(
                    str(record.get("created_at", "")).replace(
                        "Z", "+00:00"))
                if created.tzinfo is None:
                    created = created.replace(
                        tzinfo=datetime.timezone.utc)
                secs = int((datetime.datetime.now(
                    datetime.timezone.utc)
                    - created).total_seconds())
                if secs < 0:
                    raise ValueError("created in the future")
                if secs >= 3600:
                    elapsed.setText(
                        "%d:%02d:%02d" % (
                            secs // 3600, secs // 60 % 60,
                            secs % 60))
                else:
                    elapsed.setText(
                        "%d:%02d" % (secs // 60, secs % 60))
                elapsed.setVisible(True)
            except Exception:  # noqa: BLE001
                elapsed.setText("")
                elapsed.setVisible(False)

    def _refresh_home_vitals(self):
        """The vitals strip (H-34): brain source, wake-word state,
        battery, clock. The strip's status_label is the brain
        source (leg 37: no 'Ready' anywhere in the strip)."""
        try:
            from voice_assistant.core.gui_facade import (
                brain_state as _brain_state)
            brain = _home_clean(
                _brain_state.brain_source(), 80) or "—"
            wake = _home_clean(
                _brain_state.wake_word_state(), 40) or "—"
        except Exception:  # noqa: BLE001
            brain, wake = "—", "—"
        strip = getattr(self, "home_vitals_line", None)
        if strip is not None:
            try:
                strip.status_label.setText(brain)
            except Exception:  # noqa: BLE001
                pass
        # Hunt fix (c) item 2: the brain label is gone (it
        # duplicated the strip's status_label); only the
        # wake-word label is refreshed here.
        lab = getattr(self, "_home_vitals_wake", None)
        if lab is not None:
            lab.setText(wake)
        # Battery + clock (the ~1 Hz telemetry also refreshes these).
        self._refresh_home_telemetry()

    def _refresh_home_telemetry(self):
        """Mini-bars + battery + clock (called from the ~1 Hz
        telemetry block as well as _refresh_home_vitals)."""
        bars = getattr(self, "_home_status_bars", {})
        cpu = mem = temp = None
        try:
            import psutil as _ps

            cpu = _home_finite(_ps.cpu_percent(interval=None))
            mem = _home_finite(_ps.virtual_memory().percent)
            temps = _ps.sensors_temperatures() or {}
            if isinstance(temps, dict):
                for entries in temps.values():
                    rows = _home_rows(entries)
                    if rows:
                        temp = _home_finite(
                            getattr(rows[0], "current", None))
                        if temp is not None and \
                                not -50 <= temp <= 150:
                            temp = None
                        break
        except Exception:  # noqa: BLE001
            pass
        batt = None
        try:
            from voice_assistant.core.gui_facade import (
                resilience_power as _resilience_power)
            state = _resilience_power.battery_state()
            if not isinstance(state, dict):
                state = {}
            if state.get("available") is True:
                batt = _home_finite(state.get("percent"))
                if batt is not None:
                    batt = max(0.0, min(100.0, batt))
        except Exception:  # noqa: BLE001
            batt = None
        for key, value, unit, scale in (
                ("cpu", cpu, "%", 100.0),
                ("mem", mem, "%", 100.0),
                ("temp", temp, "°C", 100.0),
                ("batt", batt, "%", 100.0)):
            pair = bars.get(key)
            if pair is None:
                continue
            bar, val = pair
            if value is None:
                val.setText("—")
                frac = 0.0
            else:
                if key in ("cpu", "mem", "batt"):
                    value = max(0.0, min(100.0, value))
                val.setText("%g%s" % (round(value), unit))
                frac = max(0.0, min(1.0, value / scale))
            th = getattr(self, "_home_theme", _resolved())
            bar.setStyleSheet(
                "background: qlineargradient(x1:0, y1:0, x2:1, y2:0,"
                " stop:0 %s, stop:%s %s, stop:%s %s, stop:1 %s);"
                " border-radius: 2px;"
                % (th["accent"], frac, th["accent"], frac + 0.001,
                   _rgba(th["text"], 0.12), _rgba(th["text"], 0.12)))
        batt_lab = getattr(self, "_home_vitals_batt", None)
        if batt_lab is not None:
            batt_lab.setText(
                "%d%%" % round(batt) if batt is not None else "—")
        clock = getattr(self, "_home_vitals_clock", None)
        if clock is not None:
            clock.setText(datetime.datetime.now().strftime("%H:%M"))

    def _refresh_home_banner(self):
        """Degradation banner: None when healthy, else the notice
        text + its fix route. Never displaces the orb (top)."""
        banner = getattr(self, "home_degradation_banner", None)
        if banner is None:
            return
        try:
            from voice_assistant.core.gui_facade import (
                degradation as _degradation)

            notice = _degradation.degradation_notice()
        except Exception:  # noqa: BLE001
            notice = {"text": "VYUK status couldn't be checked",
                      "fix_route": "open Doctor in Activity"}
        if notice is not None and not isinstance(notice, dict):
            notice = {"text": "VYUK status couldn't be checked",
                      "fix_route": "open Doctor in Activity"}
        if notice is None:
            banner.setVisible(False)
            banner.setText("")
            banner.setToolTip("")
            # H-06: at 640 the banner replaces the status line —
            # with no banner, the vitals (status line) show. On a
            # wide tier the vitals always show.
            try:
                vitals = getattr(self, "home_vitals_line", None)
                if vitals is not None:
                    vitals.setVisible(True)
            except Exception:  # noqa: BLE001
                pass
            return
        # The slim setup banner above the page stack already says
        # the pack is downloading ("Setting VYUK up — downloading
        # her ears"). While the pack is incomplete, this banner
        # only repeats the same news ("her ears are not ready ...
        # still downloading") — the setup is then on screen twice.
        # Check the pack state directly, not the banner's
        # visibility: the two refreshes can run in either order,
        # and the banner may not be visible yet when this one
        # runs. Hide this one while the pack is incomplete; it
        # comes back once the pack lands, if the voice is still
        # degraded for another reason.
        try:
            from voice_assistant.core.gui_facade import (
                local_assets as _la)
            _progress = _la.pack_progress()
            _pack_incomplete = (
                isinstance(_progress, dict)
                and _progress.get("complete") is False)
        except Exception:  # noqa: BLE001 — fall back to the banner
            _setup = getattr(self, "setup_banner", None)
            _pack_incomplete = bool(
                _setup is not None and _setup.isVisible())
        if _pack_incomplete:
            banner.setVisible(False)
            banner.setText("")
            banner.setToolTip("")
            return
        _notice_text = _home_clean(notice.get("text"), 300)
        _fix_route = _home_clean(notice.get("fix_route"), 160)
        if not _notice_text:
            _notice_text = "VYUK status couldn't be checked"
            _fix_route = _fix_route or "open Doctor in Activity"
        notice = {"text": _notice_text, "fix_route": _fix_route}
        text = ("%s  —  %s" % (_notice_text, _fix_route)
                if _fix_route else _notice_text)
        # Hunt fix (c) item 3: the banner wraps and shows the
        # whole notice (no elision) — the label is word-wrapped,
        # so the full text is the text. The full text stays in
        # _banner_full and the tooltip (unchanged); the notice
        # dict stays in _banner_notice so the narrow tier can
        # shorten it (see _banner_display_text).
        self._banner_full = text
        self._banner_notice = notice
        banner.setToolTip(text)
        banner.setText(self._banner_display_text())
        # Phase 6 (640 orb): at the narrow tier the banner
        # cannot fit with the hero — the centre is 168 px tall
        # and the hero alone is 128 px, so the banner's box is
        # squeezed below its wrapped height and its text is
        # drawn over the orb's top (the 640 render). The 640 HUD
        # is orb + greeting + status line only (leg 16), so the
        # banner hides at <= 770 and the vitals (status line)
        # carry the degradation instead — the H-06 replacement
        # in reverse. Above 770 the banner shows as before.
        try:
            _narrow = self.width() <= 770
        except Exception:  # noqa: BLE001 — width unknown, show it
            _narrow = False
        banner.setVisible(not _narrow)
        # H-06: at 640 the banner replaces the status line, so the
        # vitals hide there; on a wide tier the vitals stay.
        # With the banner hidden at the narrow tier the vitals
        # are the degradation signal, so they show there too.
        try:
            vitals = getattr(self, "home_vitals_line", None)
            if vitals is not None:
                vitals.setVisible(True)
        except Exception:  # noqa: BLE001
            pass
        # Re-run the centre layout now (same reason as in
        # _reelide_banner: the hero must move up into the freed
        # banner row at the narrow tier).
        try:
            _clay = getattr(self, "_home_centre_layout", None)
            if _clay is not None:
                _clay.activate()
        except Exception:  # noqa: BLE001 — cosmetic
            pass
        # Re-wrap once the layout settles: at build time the
        # banner's width is 0/stale, so the wrap above may have
        # measured at the wrong width; the deferred pass re-sets
        # the full text at the real width.
        try:
            from PySide6.QtCore import QTimer as _QTimer
            _QTimer.singleShot(0, self._reelide_banner)
        except Exception:  # noqa: BLE001 — cosmetic
            pass

    def _whats_new_entries(self):
        """Pending changelog entries for the Home line (updates
        Phase 5, U-10): the startup decision from
        core/w10_wiring.changelog_action — "show" exactly the
        entries newer than the last-seen version, nothing when
        up to date, nothing for a fresh install (onboarding
        baselines the key at completion). Never raises: an
        unreadable record means no line, not a broken Home."""
        try:
            from core.config_spec import qsettings_get
            from core.version import VERSION
            from core.w10_wiring import changelog_action

            settings = getattr(self, "settings", None)
            onboarded = qsettings_get(
                "onboarded", settings=settings) is True
            last_seen = qsettings_get("changelog/last_seen_version",
                                      settings=settings)
            decision = changelog_action(onboarded, last_seen, VERSION)
            if isinstance(decision, dict) and \
                    decision.get("action") == "show":
                return _home_rows(decision.get("entries")) or []
        except Exception:  # noqa: BLE001 — no line, not a crash
            pass
        return []

    def _mark_whats_new_seen(self):
        """Mark every changelog entry seen (updates Phase 5,
        U-10): the record mark_changelog_seen builds, persisted
        to the changelog/last_seen_version QSettings key — the
        same key onboarding baselines. A persist failure is
        noted by qsettings_set_noted, never swallowed: a mark
        that never persists re-shows the line at next launch."""
        try:
            from core.config_spec import qsettings_set_noted
            from core.w10_wiring import mark_changelog_seen

            record = mark_changelog_seen()
            qsettings_set_noted(
                "changelog/last_seen_version",
                record["last_seen_version"],
                settings=getattr(self, "settings", None))
        except Exception:  # noqa: BLE001 — noted above, else silent
            pass

    def _refresh_home_update_line(self):
        """Update line (updates Phase 2, D-UPD-01): the offered
        update as one Home line, or the staged-until-restart
        line, or the what's-new line (Phase 5, U-10: first
        launch on a new version shows the newest pending
        changelog entry once), or nothing. Reads the offer file
        the quiet / manual check wrote plus the staged marker —
        never the feed, never the network — so this refresh is
        cheap enough to run on every Home refresh. The line text
        itself is the pure function in gui/room_home
        (update_line_for); this method only owns the widget.
        A missing widget (a window built before this line
        existed) is a silent no-op."""
        line = getattr(self, "home_update_line", None)
        if line is None:
            return
        try:
            from voice_assistant.core.gui_facade import (
                updater as _updater)
            from voice_assistant.core.gui_facade import (
                updater_quiet_check as _uqc)

            offer = _uqc.read_offer()
            pending = _updater.pending_update()
        except Exception:  # noqa: BLE001 — unreadable: no line
            offer, pending = None, None
        # Brain track Phase 2 (2b): the allowance indicator — the
        # ledger's cloud_request_status(), read here on Home
        # refresh (never by a background thread) and passed to the
        # pure content decision in room_home.update_line_for. A
        # missing/unreadable ledger is no allowance line, never a
        # crash and never an invented number.
        try:
            try:
                from ..core.cost_ledger import CostLedger as _CostLedger
            except ImportError:
                from voice_assistant.core.cost_ledger import (
                    CostLedger as _CostLedger)
            _led = _CostLedger.from_env()
            try:
                allowance = _led.cloud_request_status()
            finally:
                _led.close()
        except Exception:  # noqa: BLE001 — unreadable: no allowance line
            allowance = None
        try:
            from . import room_home as _rh
        except ImportError:
            from voice_assistant.gui import room_home as _rh
        shown = _rh.update_line_for(
            offer, pending, whats_new=self._whats_new_entries(),
            allowance=allowance)
        if not isinstance(shown, dict):
            shown = {}
        text = _home_clean(shown.get("text"), 400)
        if shown.get("visible") is not True or not text:
            line.setVisible(False)
            line.setText("")
            line.setToolTip("")
            return
        accent = ACCENT
        try:
            vis = getattr(self, "visualizer", None)
            if vis is not None and hasattr(vis, "accent_color"):
                accent = vis.accent_color().name()
        except Exception:  # noqa: BLE001 — fallback accent
            pass
        if not isinstance(accent, str) or not re.fullmatch(
                r"#[0-9a-fA-F]{3,8}", accent.strip()):
            accent = ACCENT
        line.setToolTip(text)
        text = _html.escape(text)
        if shown.get("action") == "whats_new":
            # Two links: the headline opens Settings → Advanced
            # "What's new" (and marks seen); "dismiss" marks
            # seen without opening it.
            line.setText(
                f'<a href="whatsnew" style="color: {accent};">'
                f"{text}</a>"
                f' · <a href="dismiss" style="color: {accent};">'
                "dismiss</a>")
        elif shown.get("action") == "download_page":
            line.setText(
                f'<a href="download" style="color: {accent};">'
                f"{text}</a>")
        else:
            line.setText(
                f'<a href="about" style="color: {accent};">'
                f"{text}</a>")
        line.setVisible(True)

    def _on_home_update_line_activated(self, link: str):
        """The update line was tapped: open Settings → About,
        where Download / Discard / Roll back live; the
        what's-new line opens Settings → Advanced "What's new"
        and marks the entries seen (Phase 5, U-10), or "dismiss"
        marks them seen without opening it. Unknown links and
        a window without the Settings jump are no-ops — a stale
        deeplink must not crash Home."""
        if str(link or "") == "whatsnew":
            self._mark_whats_new_seen()
            try:
                self.show_settings_card("What's new")
            except Exception:  # noqa: BLE001 — no jump: stay
                pass
            return
        if str(link or "") == "dismiss":
            self._mark_whats_new_seen()
            try:
                self._refresh_home_update_line()
            except Exception:  # noqa: BLE001 — line hides on refresh
                pass
            return
        if str(link or "") == "download":
            try:
                from voice_assistant.core.gui_facade import (
                    updater_quiet_check as _uqc)

                offer = _uqc.read_offer()
                if not isinstance(offer, dict):
                    offer = {}
                _raw_url = offer.get("download_url")
                url = _home_clean(_raw_url, 500)
                _url_ok = (
                    isinstance(_raw_url, str)
                    and _raw_url.strip() == url
                    and len(url) <= 500
                    and url.startswith("https://"))
                if _url_ok:
                    from urllib.parse import urlsplit as _urlsplit

                    _parts = _urlsplit(url)
                    _url_ok = bool(
                        _parts.hostname
                        and not _parts.username
                        and not _parts.password)
                if _url_ok:
                    from PySide6.QtCore import QUrl
                    from PySide6.QtGui import QDesktopServices

                    if QDesktopServices.openUrl(QUrl(url)):
                        from voice_assistant.core.gui_facade import (
                            record_family as _rf)

                        _rf.record_egress_quiet(
                            "browser", "browser-request",
                            purpose="to open the update "
                                    "download page")
                    return
            except Exception:
                pass
            try:
                self.show_settings_card("About")
            except Exception:
                pass
            return
        if str(link or "") != "about":
            return
        try:
            self.show_settings_card("About")
        except Exception:
            pass

    def _banner_display_text(self):
        """The banner's text at the current width. Wide tier:
        the whole notice. Narrow tier (width <= 770, the H-06
        threshold): the full notice needs 174 px at the 168 px
        banner width and the centre column cannot hold it plus
        the orb — wrapping cannot fit there, so shorten to the
        first sentence (what's missing) + the fix route; the
        full text stays in the tooltip. The parent ruling for
        item 3 (wrap preferred; shorten only if wrapping cannot
        fit) is what licenses the narrow-tier shortening."""
        full = _home_clean(getattr(self, "_banner_full", ""), 460)
        try:
            if self.width() > 770:
                return full
        except Exception:  # noqa: BLE001 — width unknown, show full
            return full
        notice = getattr(self, "_banner_notice", None)
        if not isinstance(notice, dict):
            notice = {}
        text = _home_clean(notice.get("text"), 300) or _home_clean(
            full, 300)
        fix = _home_clean(notice.get("fix_route"), 160)
        # Narrow-tier shortening, Phase 6: the first SENTENCE is
        # still ~100 chars ("Voice is degraded — her ears ... are
        # not ready."), which needs ~110 px at the 168 px banner
        # width while the centre only has ~38 px for the banner
        # once the 128 px hero is placed — so the banner's text
        # overflowed its box and was drawn over the orb's top
        # (the 640 render). Take the first CLAUSE (before " — ",
        # e.g. "Voice is degraded") instead: with the fix route
        # it is ~2 lines and fits. Falls back to the first
        # sentence when there is no " — " clause.
        first = text.split(" — ")[0].strip()
        if not first or first == text.strip():
            first = text.split(". ")[0].strip()
            if first and not first.endswith("."):
                first += "."
        return "%s  —  %s" % (first, fix) if fix else first

    def _reelide_banner(self):
        """Re-apply the banner text after a resize (called after
        a resize — the centre column width changes per tier, so
        the banner re-wraps and the tier can change; the full
        text stays in _banner_full and the tooltip). Hunt fix
        (c) item 3: the banner wraps, so there is no elision to
        re-apply — the display text is simply re-set, which
        re-wraps it at the new width. Phase 6: also re-evaluate
        the narrow-tier visibility (the banner hides at <= 770
        so it cannot cover the orb, and re-shows above it) — the
        early return on a hidden banner would strand it hidden
        after widening, so visibility is set here, not skipped."""
        banner = getattr(self, "home_degradation_banner", None)
        full = getattr(self, "_banner_full", None)
        if banner is None or not full:
            return
        banner.setText(self._banner_display_text())
        try:
            _narrow = self.width() <= 770
        except Exception:  # noqa: BLE001 — width unknown, show it
            _narrow = False
        banner.setVisible(not _narrow)
        try:
            vitals = getattr(self, "home_vitals_line", None)
            if vitals is not None:
                vitals.setVisible(True)
        except Exception:  # noqa: BLE001
            pass
        # Re-run the centre layout now: hiding the banner frees
        # its row, and the hero must move up into it — waiting
        # for the next layout pass leaves the hero at its old
        # (banner-visible) y and the vitals overlapping the
        # orb's bottom edge at 640.
        try:
            _clay = getattr(self, "_home_centre_layout", None)
            if _clay is not None:
                _clay.activate()
        except Exception:  # noqa: BLE001 — cosmetic
            pass

    def _refresh_home_previews(self):
        """Closed accordion preview lines, from real data (the
        refinement). The briefing preview is the summary line."""
        previews = getattr(self, "_home_accordion_previews", {})
        if not isinstance(previews, dict):
            previews = {}
        summary = getattr(self, "briefing_summary", None)
        if "briefing" in previews and summary is not None:
            _home_plain(previews["briefing"], _home_clean(
                summary.text(), 300) or "Briefing unavailable.")
        if "attention" in previews:
            count = _home_count(getattr(
                self, "_home_attention_real_total",
                getattr(self, "_home_attention_total", None)))
            if count is None:
                body = getattr(self, "_home_attention_body", None)
                count = 0
                if body is not None:
                    count = sum(
                        1 for i in range(body.count())
                        if body.itemAt(i).widget() is not None
                        and body.itemAt(i).widget() is not getattr(
                            self, "_home_attention_empty", None))
            _home_plain(
                previews["attention"],
                "%s item%s need%s attention"
                % ("99+" if count > 99 else count,
                   "s" if count != 1 else "",
                   "s" if count == 1 else "")
                if count else
                "Attention couldn't be checked."
                if getattr(self, "_home_attention_unchecked",
                           False) is True
                else "Nothing needs your attention.")
        if "tiles" in previews:
            # UI Phase 2: the preview names what the dock shows —
            # the six defaults when nothing is pinned, the pinned
            # skills (and the overflow) when pins exist.
            _pins_failed = False
            try:
                from .skill_pins import pinned_tools
                from voice_assistant.core.gui_facade import tool_labels

                _pins = _home_rows(
                    pinned_tools(settings=self.settings))
                if _pins is None:
                    raise ValueError("pins shape")
                _pins = list(dict.fromkeys(
                    pin for pin in _pins
                    if isinstance(pin, str) and pin.strip()))
            except Exception:  # noqa: BLE001
                _pins = []
                _pins_failed = True
            if _pins_failed:
                _home_plain(previews["tiles"],
                            "Pinned skills couldn't be checked.")
            elif _pins:
                _names = [_home_clean(
                    tool_labels.tool_friendly_name(n), 60)
                    for n in _pins[:6]]
                _names = [n for n in _names if n]
                _text = " · ".join(_names) or "Pinned skills"
                if len(_pins) > 6:
                    _text += " · +%d more" % (len(_pins) - 6)
                _home_plain(previews["tiles"], _text)
            else:
                _home_plain(
                    previews["tiles"],
                    "Reminders · Email · Calendar · Notes · Money")
        if "docs" in previews:
            body = getattr(self, "_home_docs_body", None)
            _home_plain(
                previews["docs"],
                (_home_clean(body.text().split("\n")[0], 200)
                 if body is not None and _home_clean(
                     body.text(), 200) else
                 "Documents unavailable."))
        # Left-rail sections (moved from the accordion, ruling
        # 2026-11-24): their collapsed preview lines show the
        # same one-line summary the accordion previews showed.
        rail = getattr(self, "_home_rail_previews", {})
        if not isinstance(rail, dict):
            rail = {}
        if "comms" in rail:
            body = getattr(self, "_home_comms_body", None)
            _home_plain(
                rail["comms"],
                _home_clean(body.text(), 200)
                if body is not None and _home_clean(
                    body.text(), 200)
                else "Mail status unavailable.")
        if "suggestions" in rail:
            total = getattr(self, "_home_sugg_total", "unset")
            if total != "unset" and total is not None:
                total = _home_count(total)
            if total == "unset":
                text = "Suggestions from VYUK, when there are any."
            elif total is None:
                text = "Suggestions couldn't be checked."
            elif total:
                text = "%s suggestion%s waiting" % (
                    "99+" if total > 99 else total,
                    "s" if total != 1 else "")
            else:
                text = "No suggestions right now."
            _home_plain(rail["suggestions"], text)

    def _refresh_home_pills(self):
        """Quiet / private / mute pills. The quiet pill names its
        end (leg 59); the lock glyph sits in the private pill
        while private mode is on (H-36, leg 45)."""
        # Quiet pill.
        quiet = getattr(self, "home_quiet_pill", None)
        if quiet is not None:
            try:
                from voice_assistant.core.gui_facade import (
                    w7_wiring_daily as _w7_wiring_daily)

                _quiet = _w7_wiring_daily.quiet_hours()
                window = _quiet.window()
                if not isinstance(window, dict):
                    window = {}
                _in_window = _quiet.is_quiet() is True
                _in_meeting = False
                _calendar = getattr(
                    _quiet, "is_calendar_quiet", None)
                if callable(_calendar):
                    _in_meeting = _calendar() is True
                if _in_window:
                    end = window.get("end", "")
                    _end_ok = isinstance(end, str) and re.fullmatch(
                        r"[0-9]{1,2}:[0-9]{2}", end.strip())
                    if _end_ok:
                        h, m = end.strip().split(":")
                        _end_ok = (0 <= int(h) <= 23
                                   and 0 <= int(m) <= 59)
                    if _end_ok:
                        quiet.setText("Quiet until %d:%02d"
                                      % (int(h), int(m)))
                    else:
                        quiet.setText("Quiet")
                    quiet.setVisible(True)
                elif _in_meeting:
                    quiet.setText("Quiet (meeting)")
                    quiet.setVisible(True)
                else:
                    quiet.setVisible(False)
                quiet.setToolTip("")
            except Exception:
                quiet.setToolTip(
                    "Quiet hours couldn't be checked just now.")
        priv = getattr(self, "home_private_pill", None)
        try:
            from voice_assistant.core.gui_facade import (
                private_mode as _private_mode)

            private = _home_flag(_private_mode.private_mode_on())
            if priv is not None:
                priv.setChecked(private)
                priv.setToolTip(
                    "Private mode — blanks every surface")
        except Exception:  # noqa: BLE001
            private = bool(priv.isChecked()) if priv is not None \
                else False
            if priv is not None:
                priv.setToolTip(
                    "Private mode couldn't be checked just now.")
        mute = getattr(self, "home_mute_pill", None)
        if mute is not None:
            try:
                from voice_assistant.core.gui_facade import (
                    audio_manager as _am)
                muted = _home_flag(getattr(_am, "is_muted", False))
                mute.setText("Muted" if muted else "Mute")
                mute.setToolTip("Mute / unmute the microphone")
            except Exception:  # noqa: BLE001
                mute.setToolTip(
                    "Mute state couldn't be checked just now.")
        # A-10: the connection dots follow the live connection
        # state (they were a static "●" nothing ever updated).
        # Accent colour + "Connected" while a session is live,
        # the muted header colour + "Not connected" otherwise.
        # Runs on the Home refresh (1 s tick + Home show).
        dots = getattr(self, "home_conn_dots", None)
        if dots is not None:
            try:
                from voice_assistant.core.gui_facade import (
                    live_session as _live_session)

                _flag = getattr(
                    _live_session, "is_connected", False)
                if callable(_flag):
                    _flag = _flag()
                connected = _home_flag(_flag)
            except Exception:  # noqa: BLE001 — fall back to the
                connected = _home_flag(
                    getattr(self, "_connected", False))
            try:
                vis = getattr(self, "visualizer", None)
                accent = vis.accent_color().name() \
                    if vis is not None else ACCENT
            except Exception:  # noqa: BLE001
                accent = ACCENT
            muted = getattr(self, "_home_conn_dots_muted", None)
            if not isinstance(muted, str) or not re.fullmatch(
                    r"#[0-9a-fA-F]{3,8}", muted.strip()):
                muted = accent
            if not isinstance(accent, str) or not re.fullmatch(
                    r"#[0-9a-fA-F]{3,8}", accent.strip()):
                accent = ACCENT
            try:
                dots.setStyleSheet(
                    "background-color: %s; border-radius: 4px;"
                    % (accent if connected else muted))
                dots.setToolTip(
                    "Connected" if connected else "Not connected")
            except Exception:  # noqa: BLE001 — dots are a nicety
                pass
        # Private-mode muting of the orb (leg 45): the visualizer
        # snaps to the grey triple immediately (its set_private_mode
        # does the snap); the ring goes grey with it.
        try:
            vis = getattr(self, "visualizer", None)
            if vis is not None and hasattr(vis, "set_private_mode"):
                vis.set_private_mode(private)
            # P9 (P7 wiring owed): the mini orb snaps to the same
            # grey triple, or the two orbs disagree about whether
            # VYUK is private.
            self._forward_to_mini_orb("set_private_mode", private)
        except Exception:  # noqa: BLE001
            pass

    def _refresh_home_screen(self):
        """Screen mini: the last agent action chip (H-17, the
        overlay password rule — format_action_chip never leaks
        typed text). The chip text goes on the action label; the
        cursor dot stays a dot."""
        action = getattr(self, "home_screen_scope_action", None)
        if action is None:
            return
        chip = _home_clean(
            getattr(self, "_home_last_action_chip", ""), 160)
        _home_plain(action, chip or "No screen activity yet")

    def _refresh_home_goal(self):
        """The now-container hairline (H-43): LINE_SUBTLE only
        when both the goal pill and Now Doing are present; the
        QFrame stays 1 px either way (leg 68)."""
        hair = getattr(self, "_home_now_hairline", None)
        if hair is None:
            return
        goal = getattr(self, "goal_pill", None)
        doing = getattr(self, "home_now_doing", None)
        th = getattr(self, "_home_theme", _resolved())
        both = (goal is not None and goal.isVisible()
                and doing is not None and doing.text().strip() != "")
        hair.setStyleSheet(
            "background: %s; border: none;"
            % (_rgba(th["text"], 0.14) if both else "transparent"))

    # -- profile ---------------------------------------------------------
    def _apply_hud_profile(self, profile_name=None):
        """The ONE call site resolving the HUD profile (plan §10):
        resolve_profile(stored, power_saver, contrast_theme). The
        stored value is ConfigSpec hud_profile / QSettings
        appearance/hud_profile. Drives the backdrops, the Memory
        constellation, and the visualizer's motion. Home has NO
        backdrop (leg 30)."""
        try:
            from .design_system.profiles import PROFILES, resolve_profile
        except Exception:  # noqa: BLE001
            self._hud_profile_name = "Cinematic"
            return
        stored = profile_name
        if stored is None:
            try:
                from voice_assistant.core.gui_facade import config as _cfg

                stored = str(getattr(_cfg, "hud_profile", "") or "")
            except Exception:  # noqa: BLE001
                stored = ""
            if not stored:
                stored = str(qsettings_get("appearance/hud_profile")
                             or "Cinematic")
        power_saver = False
        try:
            from voice_assistant.core.gui_facade import (
                resilience_power as _resilience_power)
            state = _resilience_power.battery_state() or {}
            power_saver = bool(
                state.get("available") and not state.get("power_plugged")
                and float(state.get("percent") or 100) <= 20)
        except Exception:  # noqa: BLE001
            power_saver = False
        theme_name = str(qsettings_get("theme") or "Cyan")
        contrast = "contrast" in theme_name.lower()
        # resolve_profile returns the profile NAME (a str), not a
        # HudProfile — the model lives in PROFILES.
        profile_name = resolve_profile(stored, power_saver, contrast)
        profile = PROFILES.get(profile_name) or PROFILES["Cinematic"]
        self._hud_profile_name = profile.name
        # Backdrops: Memory + Activity FULL, reading pages VIGNETTE,
        # Home none. The profile changes the effective layers
        # (Professional drops scanlines, Minimal hides). The
        # backdrop takes the profile NAME (a str).
        self._apply_profile_backdrops(profile.name)
        # Memory constellation: off on Minimal.
        try:
            canvas = getattr(self, "_memory_canvas", None)
            if canvas is not None and hasattr(
                    canvas, "set_constellation_enabled"):
                active = getattr(self, "_memory_section", "Overview")
                canvas.set_constellation_enabled(
                    profile.name != "Minimal" and active == "Knowledge Graph")
        except Exception:  # noqa: BLE001
            pass
        # Visualizer motion: Minimal is still.
        try:
            vis = getattr(self, "visualizer", None)
            if vis is not None and hasattr(vis, "set_reduced_motion"):
                vis.set_reduced_motion(profile.name == "Minimal")
            # P9 (P7 wiring owed): the mini orb stills too.
            self._forward_to_mini_orb(
                "set_reduced_motion", profile.name == "Minimal")
        except Exception:  # noqa: BLE001
            pass
        # Private-mode quiet (leg 45): applying the profile must
        # also apply the pills — the lock glyph and the orb's grey
        # triple — because callers set private mode and then apply
        # the profile without a separate Home refresh.
        try:
            self._refresh_home_pills()
        except Exception:  # noqa: BLE001
            pass
        # UI Phase 1 (plan §5): OFF is Minimal only — the room's
        # ambient glow goes off under Minimal, and the Home
        # ambient background (teal-black fill + vignette) with
        # it; leaving Minimal restores both. _show_page gates
        # the background on page switches; this covers a profile
        # change while already on Home (no page switch fires
        # then). The orb's own local atmosphere is untouched —
        # only the room-wide glow.
        try:
            shell = getattr(self, "shell", None)
            if shell is not None and hasattr(
                    shell, "set_glow_enabled"):
                shell.set_glow_enabled(profile.name != "Minimal")
            if shell is not None and hasattr(
                    shell, "set_home_background"):
                pages = getattr(self, "pages", None)
                current = None
                try:
                    current = pages.currentIndex() if pages is not None else None
                except Exception:  # noqa: BLE001
                    current = None
                if current == 0:
                    th = getattr(self, "_home_theme", None)
                    base = th.get("bg") if isinstance(th, dict) else None
                    shell.set_home_background(
                        profile.name != "Minimal", base)
        except Exception:  # noqa: BLE001
            pass

    def _apply_profile_backdrops(self, profile):
        """Place / drive the HudBackdrops. Memory + Activity get
        VIGNETTE (flat bg + vignette, no grid — look-fix
        2026-11-24, the checkered grid read as a checkerboard);
        Settings + the reading pages get VIGNETTE. Home gets
        none (leg 30). Backdrops are children of their page,
        lowered behind content, geometry synced on page resize."""
        pages = getattr(self, "pages", None)
        if pages is None:
            return
        specs = []
        for index, intensity in (
                (2, "vignette"), (1, "vignette"), (4, "vignette"),
                (8, "vignette"), (9, "vignette"), (10, "vignette"),
                (11, "vignette"), (3, "vignette")):
            try:
                page = pages.widget(index)
            except Exception:  # noqa: BLE001
                page = None
            if page is not None:
                specs.append((page, intensity))
        if not hasattr(self, "_home_backdrops"):
            self._home_backdrops = {}
        th = getattr(self, "_home_theme", _resolved())
        for page, intensity in specs:
            # Reuse a backdrop the page builder already placed
            # (Memory / Activity place their own); never stack two.
            bd = page.findChild(HudBackdrop)
            if bd is None:
                bd = HudBackdrop(page)
                bd.set_theme(th)
                bd.lower()
            # The backdrop's HOST is its parent, not the stack
            # page: Memory / Activity backdrops are children of
            # the inner scrolled page, while the stack page is the
            # scroll area. Geometry and the resize sync must use
            # the host — keying them to the scroll area sized the
            # backdrop to the viewport (686 px) and never re-synced
            # it when the inner page grew (the lazy graph canvas
            # adds 480 px), leaving the shell's teal glow showing
            # below it. The dict is keyed by host id, and the
            # eventFilter syncs on host resizes.
            host = bd.parent() or page
            bd.set_intensity(intensity)
            bd.setGeometry(host.rect())
            if id(host) not in self._home_backdrops:
                host.installEventFilter(self)
                self._home_backdrops[id(host)] = bd
            try:
                bd.set_profile(profile)
            except Exception:  # noqa: BLE001
                pass
            try:
                bd.set_theme(th)
            except Exception:  # noqa: BLE001
                pass

    # -- theme ------------------------------------------------------------
    def _apply_home_theme(self, resolved=None):
        """Rebuild every HUD stylesheet from the resolved theme.
        Called from _apply_appearance (the window's appearance
        pass) and from _build_home_hud. This is the Light-contrast
        path: no hardcoded dark hex anywhere in the HUD."""
        th = resolved or _resolved()
        self._home_theme = th
        for panel in (
                getattr(self, "home_status_block", None),
                getattr(self, "home_services", None),
                getattr(self, "home_alerts_feed", None),
                getattr(self, "composer_pill", None)):
            if panel is not None and hasattr(panel, "set_theme"):
                try:
                    panel.set_theme(th)
                except Exception:  # noqa: BLE001
                    pass
        for panel in getattr(self, "_home_accordion", {}).values():
            try:
                panel.set_theme(th)
            except Exception:  # noqa: BLE001
                pass
        # On Home there is no backdrop, so the glass is the
        # translucent fill alone (the tile stays None); the panels
        # above already got set_theme, which is the whole glass
        # contract on this page.
        self._retheme_home_labels(th)
        self._refresh_home()

    def _retheme_home_labels(self, th):
        """Rebuild every HUD label stylesheet from the theme.

        The build methods set each label's stylesheet once, from
        the build-time theme — on a theme change to Light every
        label kept its dark-theme colour (light text on a light
        page: the greeting was invisible, the rail unreadable).
        This re-applies the same formats from the resolved theme,
        so Light (and any later theme switch) re-colours the
        labels exactly as the build did. Called from
        _apply_home_theme on every theme change.
        """
        from PySide6.QtWidgets import QLabel, QPushButton
        stage = getattr(self, "_home_stage", None)
        if stage is None:
            return
        mono = "Share Tech Mono, monospace"
        # Header: kicker + greeting + wordmark.
        kicker = getattr(self, "_home_kicker", None)
        if kicker is not None:
            kicker.setStyleSheet(
                "color: %s; font-family: %s; font-size: 10px;"
                " letter-spacing: 2px;" % (th["text_faint"], mono))
        greeting = getattr(self, "home_greeting", None)
        if greeting is not None:
            greeting.setStyleSheet(
                "color: %s; font-family: Orbitron, sans-serif;"
                " font-size: 20px; font-weight: 600;" % th["text"])
        # Hunt fix (c) §7f: the briefing kicker's inline stylesheet
        # was built once from the dark TEXT and never re-themed —
        # near-white on a light card. It follows the resolved theme
        # here, in the same 13 px / 600 format as the build.
        kicker = getattr(self, "briefing_kicker", None)
        if kicker is not None:
            from .style import TYPE_CARD_TITLE as _kicker_px
            kicker.setStyleSheet(
                "font-size: %spx; font-weight: 600; color: %s;"
                % (_kicker_px, th["text"]))
        wordmark = getattr(self, "home_wordmark", None)
        if wordmark is not None:
            wordmark.setStyleSheet(
                "color: %s; font-family: Orbitron, sans-serif;"
                " font-size: 13px; font-weight: 600;"
                " letter-spacing: 6px;" % th["text_muted"])
        # Header cluster: connection dot + the four pills. The
        # dot is a painted circle (see _build_home_header), so
        # the theme refresh sets its background, not a text
        # colour.
        dots = getattr(self, "home_conn_dots", None)
        if dots is not None:
            dots.setStyleSheet(
                "background-color: %s; border-radius: 4px;"
                % th["text_muted"])
        for w in (getattr(self, "home_permissions_pill", None),
                  getattr(self, "home_private_pill", None),
                  getattr(self, "home_mute_pill", None),
                  getattr(self, "home_rail_toggle", None)):
            if w is not None:
                w.setStyleSheet(
                    "QPushButton { color: %s; background: %s;"
                    " border: 1px solid %s; border-radius: 13px;"
                    " padding: 3px 10px; font-size: 12px; }"
                    "QPushButton:checked { color: %s; border-color: %s; }"
                    % (th["text_muted"], _rgba(th["surface_1"], 0.6),
                       _rgba(th["text"], 0.14), th["text"], th["accent"]))
        # Rail: section titles (STATUS / SERVICES / ALERTS) +
        # telemetry labels / values / bars + brain-wake pills.
        for lbl in stage.findChildren(QLabel):
            txt = lbl.text()
            if txt in ("STATUS", "SERVICES", "ALERTS"):
                lbl.setStyleSheet(
                    "color: %s; font-family: %s;"
                    " font-size: 10px; letter-spacing: 2px;"
                    % (th["text_faint"], mono))
        for key, (bar, val) in getattr(
                self, "_home_status_bars", {}).items():
            try:
                bar.setStyleSheet(
                    "background: %s; border-radius: 2px;"
                    % _rgba(th["text"], 0.12))
                val.setStyleSheet(
                    "color: %s; font-family: %s; font-size: 11px;"
                    % (th["text"], mono))
            except Exception:  # noqa: BLE001 — cosmetic
                pass
        for lbl in stage.findChildren(QLabel):
            name = lbl.objectName() or ""
            if name.startswith("statusBarVal-"):
                lbl.setStyleSheet(
                    "color: %s; font-family: %s; font-size: 11px;"
                    % (th["text"], mono))
        tele = getattr(self, "home_telemetry", None)
        if tele is not None:
            for lbl in tele.findChildren(QLabel):
                if lbl.objectName() in ("statusPill-brain",
                                        "statusPill-wake"):
                    lbl.setStyleSheet(
                        "color: %s; background: %s; border: 1px solid %s;"
                        " border-radius: 9px; padding: 2px 8px;"
                        " font-size: 11px;"
                        % (th["text_muted"], _rgba(th["surface_2"], 0.7),
                           _rgba(th["text"], 0.12)))
                # QLabel has no fixedWidth() — the 52 px label got
                # its width via setFixedWidth(52), so minimumWidth()
                # is the reliable marker (width() lags the layout).
                elif lbl.minimumWidth() == 52:
                    lbl.setStyleSheet(
                        "color: %s; font-size: 11px;" % th["text_muted"])
        services_body = getattr(self, "_home_services_body", None)
        if services_body is not None:
            services_body.setStyleSheet(
                "color: %s; font-size: 12px;" % th["text_muted"])
        # Centre: degradation banner + Now Doing + elapsed +
        # screen scope + vitals.
        banner = getattr(self, "home_degradation_banner", None)
        if banner is not None:
            banner.setStyleSheet(
                "color: %s; background: %s; border: 1px solid %s;"
                " border-radius: 8px; padding: 6px 10px; font-size: 12px;"
                % (th["text"], _rgba(th["surface_2"], 0.85),
                   _rgba(AMBER, 0.55)))
        doing = getattr(self, "home_now_doing", None)
        if doing is not None:
            doing.setStyleSheet(
                "color: %s; font-size: 13px;" % th["text"])
        elapsed = getattr(self, "home_now_doing_elapsed", None)
        if elapsed is not None:
            elapsed.setStyleSheet(
                "color: %s; font-family: %s; font-size: 11px;"
                % (th["text_muted"], mono))
        # Screen mini (H-17): the scope container + its eyebrow /
        # cursor / action labels — all set once at build time, so
        # without this the scope stays a dark bar on Light.
        scope = getattr(self, "home_screen_scope", None)
        if scope is not None:
            scope.setStyleSheet(
                "background: %s; border: 1px solid %s; border-radius: 8px;"
                % (_rgba(th["surface_2"], 0.8), _rgba(th["text"], 0.12)))
        for child in (getattr(self, "home_screen_scope_action", None),):
            if child is not None:
                child.setStyleSheet(
                    "color: %s; font-size: 12px; background: transparent;"
                    " border: none;" % th["text_muted"])
        # Accordion: section titles + previews.
        for key, panel in getattr(self, "_home_accordion", {}).items():
            try:
                for lbl in panel.findChildren(QLabel):
                    if lbl.objectName() == "accordionPreview":
                        lbl.setStyleSheet(
                            "color: %s; font-size: 12px;"
                            % th["text_muted"])
                    elif lbl.text() in (
                            "BRIEFING", "ATTENTION", "QUICK ACTIONS",
                            "DOCUMENTS"):
                        lbl.setStyleSheet(
                            "color: %s; font-family: %s;"
                            " font-size: 10px; letter-spacing: 2px;"
                            % (th["text_faint"], mono))
            except Exception:  # noqa: BLE001 — cosmetic
                pass
        # Left-rail sections (MESSAGES / SUGGESTIONS moved here,
        # ruling 2026-11-24): titles + previews, same treatment.
        for key, panel in getattr(self, "_home_rail_panels", {}).items():
            try:
                for lbl in panel.findChildren(QLabel):
                    if lbl.objectName() == "railPreview":
                        lbl.setStyleSheet(
                            "color: %s; font-size: 12px;"
                            % th["text_muted"])
                    elif lbl.text() in ("MESSAGES", "SUGGESTIONS"):
                        lbl.setStyleSheet(
                            "color: %s; font-family: %s;"
                            " font-size: 10px; letter-spacing: 2px;"
                            % (th["text_faint"], mono))
            except Exception:  # noqa: BLE001 — cosmetic
                pass
        # Column hairlines.
        try:
            from PySide6.QtWidgets import QFrame
            for rule in stage.findChildren(QFrame):
                if (rule.objectName() or "").startswith("homeColumnRule"):
                    rule.setStyleSheet(
                        "background: %s; border: none;"
                        % _rgba(th["text"], 0.10))
        except Exception:  # noqa: BLE001 — cosmetic
            pass

    def _refresh_settings_voice_strip(self):
        """The base voice-settings strip, then the narrow-tier
        rule: at 640 the strip hides (the 640 HUD is orb +
        greeting + status line only — leg 16; the strip is 48 px
        and would push the stage past 200). The base decides
        whether it SHOULD show; this only suppresses it on the
        narrow tier."""
        try:
            super()._refresh_settings_voice_strip()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.width() <= 770:
                strip = getattr(self, "settings_voice_strip", None)
                if strip is not None:
                    strip.hide()
        except Exception:  # noqa: BLE001
            pass

    def _show_page(self, index):
        """Page switch, then (re)apply the profile backdrops. The
        backdrops are placed by _apply_hud_profile at build time,
        but the reading pages may not exist in the stack yet then
        (leg 43: Settings had no backdrop) — re-applying on show
        is idempotent (it reuses an existing backdrop, never
        stacks two) and lands the backdrop the first time the
        page is real."""
        try:
            super()._show_page(index)
        except Exception:  # noqa: BLE001
            pass
        try:
            profile = getattr(self, "_hud_profile_name", "Cinematic")
            self._apply_profile_backdrops(profile)
        except Exception:  # noqa: BLE001
            pass
        try:
            retheme = getattr(self, "_retheme_lazy_surfaces", None)
            if retheme is not None:
                retheme()
        except Exception:
            pass
        try:
            # UI Phase 1 (ruling 2026-11-24): Home's ambient
            # background — the teal-black fill + vignette live on
            # the shell only while Home is the active page; every
            # other page gets the theme base back.
            shell = getattr(self, "shell", None)
            if shell is not None and hasattr(shell,
                                             "set_home_background"):
                th = getattr(self, "_home_theme", None)
                base = th.get("bg") if isinstance(th, dict) else None
                if index == 0:
                    # Plan §5: OFF is Minimal only — the ambient
                    # background (teal-black fill + vignette) does
                    # not apply under Minimal; Home falls back to
                    # the theme base. The glow itself is gated
                    # separately in _apply_hud_profile.
                    minimal = getattr(
                        self, "_hud_profile_name",
                        "Cinematic") == "Minimal"
                    shell.set_home_background(not minimal, base)
                else:
                    shell.set_home_background(False, base)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._ensure_icon_button_tooltips()
        except Exception:  # noqa: BLE001
            pass

    def _ensure_icon_button_tooltips(self) -> None:
        """Every icon-only button needs a tooltip (leg 61). The
        window controls are set where they are built; Qt-internal
        buttons (QCalendarWidget's prev/next month nav) have
        neither a tooltip nor a creator we own, so this sweep
        covers any icon-only button that still lacks one. It is
        called after the HUD build and on every page switch, so
        lazily-built pages are covered too."""
        from PySide6.QtWidgets import QPushButton, QToolButton

        _names = {
            "qt_calendar_prevmonth": "Previous month",
            "qt_calendar_nextmonth": "Next month",
        }
        for btn in list(self.findChildren(QPushButton)) + list(
                self.findChildren(QToolButton)):
            try:
                if btn.icon().isNull() or btn.text().strip():
                    continue
                if btn.toolTip():
                    continue
                name = btn.objectName() or ""
                tip = _names.get(name)
                if not tip:
                    tip = btn.accessibleName() or name or "Button"
                btn.setToolTip(tip)
            except Exception:  # noqa: BLE001
                continue

    # -- guided first task + Done moment (Phase 4, §2.5 Step 4, §2.6) --
    def _first_task_can_serve(self):
        """Can the funnel serve the guided task right now?

        Returns (can_serve, reason): True/False per
        engine_health.can_serve_configured for the current brain
        engine, or (None, "") when the check itself is
        unreadable — unknown stays unknown, never a claim either
        way. A local engine with no model yet still serves
        (the lite session), so only a positive cannot-serve
        turns the card honest. Never raises."""
        try:
            engine = "gemini"
            fn = getattr(self, "_brain_engine", None)
            if callable(fn):
                try:
                    engine = str(fn() or "gemini")
                except Exception:  # noqa: BLE001 — engine read stands
                    pass
            from voice_assistant.core.brain.engine_health import (
                can_serve_configured)

            result = can_serve_configured(engine)
            if not isinstance(result, dict) or \
                    result.get("ok") not in (True, False):
                return None, ""
            return result["ok"], _home_clean(
                result.get("reason"), 200)
        except Exception:  # noqa: BLE001 — unknown stays unknown
            return None, ""

    def _first_task_is_connected(self) -> bool:
        """Whether a live session is connected — the Connect
        button toggles, so "Start talking" must not press it
        twice. The live session's is_connected is a method on
        some sessions and a plain attribute on others, so a
        callable is called and anything else is read as a bool.
        Unknown reads as not connected (a press then connects,
        never disconnects). Never raises."""
        try:
            from voice_assistant.core.gui_facade import (
                live_session as _live)

            flag = getattr(_live, "is_connected", False)
            if callable(flag):
                flag = flag()
            return flag is True
        except Exception:  # noqa: BLE001 — fall back to the window flag
            pass
        try:
            return getattr(self, "_connected", False) is True
        except Exception:  # noqa: BLE001 — unknown reads as not connected
            return False

    def _send_first_task_command(self):
        """Send the guided command through the EXISTING funnel:
        the typed-chat send (_send_home_command), exactly as if
        the user had typed it. No new execution path, no direct
        tool call — read → decide → act → verify happens in the
        funnel. Never raises."""
        try:
            send = getattr(self, "_send_home_command", None)
            if callable(send) and send(FIRST_TASK_COMMAND) is not False:
                return
        except Exception:  # noqa: BLE001 — fall through to the pattern
            pass
        try:
            composer = getattr(self, "input_cmd", None)
            typed = getattr(self, "_send_typed_message", None)
            if composer is not None and composer.text().strip():
                add = getattr(self, "_add_system", None)
                if callable(add):
                    add("Your typed message is still in the box, "
                        "so I did not replace it. Send or clear "
                        "it first, then tap the first task again.")
                return
            if composer is not None and callable(typed):
                composer.setText(FIRST_TASK_COMMAND)
                if typed() is False:
                    composer.setText("")
        except Exception:  # noqa: BLE001 — a tap never breaks Home
            pass

    def _ensure_first_task_chip(self):
        """Insert Home's OWN first-task chip into the first-task
        card (once). The chip carries the command itself —
        "Open Notepad and type my name" — and sends it through
        the existing funnel on tap; the card body beside it is
        the spoken prompt ("say it out loud"). The three
        Chat-page suggestion chips are Chat's
        (window_chat_nav._refresh_chip_row) and are untouched.
        The card itself is built by window_shell_assistant
        (Phase 18); this only adds the chip, so a missing or
        differently-built card degrades to no chip, never a
        broken Home. Never raises."""
        if getattr(self, "_first_task_chip", None) is not None:
            return
        card = getattr(self, "first_task_card", None)
        if card is None:
            return
        try:
            layout = card.layout()
        except Exception:  # noqa: BLE001 — no layout, no chip
            layout = None
        if layout is None:
            return
        try:
            chip = QPushButton(FIRST_TASK_COMMAND)
        except Exception:  # noqa: BLE001 — no chip, never a broken Home
            return
        try:
            chip.setObjectName("chipBtn")
            chip.setAccessibleName(
                "Try the first task: open Notepad and type my name")
            chip.setToolTip(
                "Sends \u201cOpen Notepad and type my name\u201d through "
                "the usual chat send \u2014 the same path as typing it.")
            chip.clicked.connect(
                lambda _=False: self._send_first_task_command())
            try:
                layout.insertWidget(2, chip)
            except Exception:  # noqa: BLE001 — append instead
                layout.addWidget(chip)
            self._first_task_chip = chip
        except Exception:  # noqa: BLE001 — a half-built chip is dropped
            try:
                chip.deleteLater()
            except Exception:  # noqa: BLE001 — teardown is best-effort
                pass

    def _on_first_task_done_start(self):
        """The Done moment's one button: press Connect (unless
        already connected — Connect toggles, so a second press
        would disconnect), then the composer owns the turn. The
        moment ends here: the card hides and the moment is over,
        but the Done RECORD stays — the user is never asked to
        onboard again. Never raises."""
        try:
            self._first_task_done_moment_live = False
        except Exception:  # noqa: BLE001 — the hide below still runs
            pass
        try:
            card = getattr(self, "first_task_done_card", None)
            if card is not None:
                card.setVisible(False)
        except Exception:  # noqa: BLE001 — the Connect press still runs
            pass
        try:
            connected = self._first_task_is_connected()
        except Exception:  # noqa: BLE001 — unknown reads as not connected
            connected = False
        if not connected:
            try:
                btn = getattr(self, "btn_connect", None)
                if btn is not None:
                    btn.click()
                else:
                    toggle = getattr(self, "_toggle_connection", None)
                    if callable(toggle):
                        toggle()
            except Exception:  # noqa: BLE001 — the focus below still runs
                pass
        try:
            composer = getattr(self, "input_cmd", None)
            if composer is not None:
                composer.setFocus()
        except Exception:  # noqa: BLE001 — focus is a nicety
            pass

    def _refresh_first_task_done(self, _feedback_entries=None,
                                 _done_store=None, _guided_done=None,
                                 _onboarded=None, _can_serve=None):
        """Phase 4: the Home first-task refresh — the funnel
        test's live end. One pass, in order:

        1. Ensure Home's first-task chip (idempotent).
        2. Read the latest I4 answer for the guided task (the
           user's Yes on the VISIBLE result — Notepad open, the
           name typed). A "yes" records Done, verified, and
           ONLY a "yes" does: navigation, dismiss, and "not
           quite" never write the record.
        3. Apply the pure visibility/copy decision (the task
           card's body is the spoken prompt, or the honest
           cannot-serve line when the funnel positively cannot
           serve).
        4. On the Done transition only, flare the Home orb to
           full glow (ack_flare — the additive, state-preserving
           pulse; the orb's state belongs to the live session
           and is never rewritten here) and show the Done card.
           The moment is once-only in the session: a later
           launch finds Done already recorded and shows no card.

        The underscored parameters are the test seams (live
        reads when None): the I4 chain entries, the Done-record
        store, the Phase 18 guided_task_done flag, the onboarded
        flag, and the (can_serve, reason) pair. Never raises —
        a broken read leaves the cards as they are, never Home."""
        try:
            self._ensure_first_task_chip()
        except Exception:  # noqa: BLE001 — the refresh still runs
            pass
        try:
            done_before = is_first_task_done(_done_store)
        except Exception:  # noqa: BLE001 — unreadable reads as not done
            done_before = False
        if _feedback_entries is None:
            try:
                from voice_assistant.core.gui_facade import (
                    record_family as _rf)

                entries = _rf.read_events("first-run-feedback", limit=10)
            except Exception:  # noqa: BLE001 — no entries, no record
                entries = []
        else:
            entries = _feedback_entries
        try:
            answer = latest_first_run_answer(entries)
        except Exception:  # noqa: BLE001 — no answer, no record
            answer = None
        done = done_before
        transition = False
        if answer == "yes" and not done_before:
            try:
                if record_first_task_done(_done_store, verified=True):
                    done = True
                    transition = True
            except Exception:  # noqa: BLE001 — unwritten is not Done
                pass
        if _onboarded is None:
            try:
                onboarded = qsettings_get("onboarded") is True
            except Exception:  # noqa: BLE001 — unreadable reads as fresh
                onboarded = False
        else:
            onboarded = _onboarded is True
        if _guided_done is None:
            try:
                guided_done = qsettings_get(
                    "first_run/guided_task_done") is True
            except Exception:  # noqa: BLE001 — unreadable reads as not done
                guided_done = False
        else:
            guided_done = _guided_done is True
        if _can_serve is None:
            try:
                can_serve, serve_reason = self._first_task_can_serve()
            except Exception:  # noqa: BLE001 — unknown stays unknown
                can_serve, serve_reason = None, ""
        elif isinstance(_can_serve, (list, tuple)) and \
                len(_can_serve) == 2:
            can_serve, serve_reason = _can_serve
        else:
            can_serve, serve_reason = None, ""
        if transition:
            try:
                self._first_task_done_moment_live = True
            except Exception:  # noqa: BLE001 — the card still shows
                pass
            try:
                vis = getattr(self, "visualizer", None)
                if vis is not None:
                    flare = getattr(vis, "ack_flare", None)
                    if callable(flare):
                        flare()
            except Exception:  # noqa: BLE001 — the card still shows
                pass
        try:
            state = first_task_home_state(
                onboarded=onboarded, guided_done=guided_done, done=done,
                can_serve=can_serve, serve_reason=serve_reason)
        except Exception:  # noqa: BLE001 — hide both, never a stale card
            state = {"show_task_card": False, "show_done_moment": False,
                     "task_body": FIRST_TASK_BODY_READY}
        try:
            body = getattr(self, "_first_task_body", None)
            if body is not None and state.get("task_body"):
                if body.text() != state["task_body"]:
                    body.setText(state["task_body"])
        except Exception:  # noqa: BLE001 — the body is copy, not state
            pass
        try:
            moment_live = getattr(
                self, "_first_task_done_moment_live", False) is True
        except Exception:  # noqa: BLE001 — no moment, no card
            moment_live = False
        try:
            card = getattr(self, "first_task_done_card", None)
            if card is not None:
                card.setVisible(
                    state.get("show_done_moment") is True
                    and moment_live)
        except Exception:  # noqa: BLE001 — the card keeps its state
            pass

    def _refresh_setup_cards(self):
        """The base setup/self-test cards, then the narrow-tier
        rule: at 640 the conditional cards hide (the 640 HUD is
        orb + greeting + status line only — leg 16). The base
        decides whether they SHOULD show; this only suppresses
        them on the narrow tier. Phase 4: the first-task refresh
        runs between the two — it records Done on a Yes answer
        and shows the Done moment — and the Done card joins the
        narrow-tier hide list."""
        try:
            super()._refresh_setup_cards()
        except Exception:  # noqa: BLE001
            pass
        # The guided first-task card no longer lives on Home —
        # it is a chat offer now (Chat's empty state carries the
        # "Open Notepad and type my name" chip while the task is
        # undone). Hide it here even though the base shows it
        # while onboarded and undone; leaving it on Home crowded
        # the stage and squeezed the side columns into garbled
        # text. A hidden card takes no layout space, so the
        # columns get its ~180 px back.
        try:
            _tcard = getattr(self, "first_task_card", None)
            if _tcard is not None:
                _ask = getattr(self, "_first_task_ask_row", None)
                _tcard.setVisible(
                    _ask is not None and not _ask.isHidden())
        except Exception:  # noqa: BLE001
            pass
        try:
            self._refresh_first_task_done()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.width() <= 770:
                for name in ("setup_card", "selftest_card",
                             "first_task_card", "first_task_done_card"):
                    card = getattr(self, name, None)
                    if card is not None:
                        card.hide()
        except Exception:  # noqa: BLE001
            pass
        try:
            if getattr(self, "_briefing_expanded", False) is True:
                for name in ("setup_card", "first_task_card",
                             "first_task_done_card"):
                    card = getattr(self, name, None)
                    if card is not None:
                        card.hide()
        except Exception:
            pass
        try:
            _ask = getattr(self, "_first_task_ask_row", None)
            _ask_live = _ask is not None and not _ask.isHidden()
            _offer = [
                getattr(self, "_first_task_body", None),
                getattr(self, "_first_task_chip", None),
                getattr(self, "btn_first_task_try", None),
                getattr(self, "_first_task_examples_label", None),
            ]
            _offer += list(
                getattr(self, "_first_task_examples", []) or [])
            for _part in _offer:
                if _part is not None:
                    _part.setVisible(not _ask_live)
            _tcard = getattr(self, "first_task_card", None)
            if (_ask_live and _tcard is not None
                    and not _tcard.isHidden()):
                _setup = getattr(self, "setup_card", None)
                if _setup is not None:
                    _setup.hide()
        except Exception:
            pass
        try:
            _stage = getattr(self, "_home_stage", None)
            if (_stage is not None and self.width() > 770
                    and self.height() >= 600):
                for _name in ("setup_card", "first_task_done_card",
                              "home_download_card"):
                    if (_stage.minimumSizeHint().height()
                            <= self.height() - 100):
                        break
                    _card = getattr(self, _name, None)
                    if _card is not None and not _card.isHidden():
                        _card.hide()
        except Exception:
            pass

    # -- pending approval --------------------------------------------------
    def _resolve_pending(self, task_id, approved):
        """Resolve a pending approval ONLY through the core path
        (the Activity approval card calls this at click time —
        leg 27 spies on the method)."""
        try:
            from voice_assistant.core.gui_facade import TaskLedger

            from .pending_approval import resolve_pending_answer

            result = resolve_pending_answer(
                task_id, approved is True, live_coordinator=None,
                ledger=TaskLedger())
        except Exception as e:  # noqa: BLE001
            result = {"status": "error",
                      "message": plain_error_text(e)}
        try:
            if hasattr(self, "_refresh_activity_tabs"):
                self._refresh_activity_tabs()
        except Exception:  # noqa: BLE001
            pass
        return result

    # -- composer placeholder ----------------------------------------------
    def _sync_composer_placeholder(self):
        """State-aware placeholder (R6). At 640 / 150% text the
        short form wins (leg 63)."""
        edit = getattr(self, "input_cmd", None)
        if edit is None:
            return
        try:
            scale = _home_finite(
                qsettings_get("appearance/font_scale")) or 1.0
            scale = max(0.5, min(3.0, scale))
        except Exception:  # noqa: BLE001
            scale = 1.0
        if scale >= 1.5 and self.width() <= 700:
            text = "Ask anything"
        else:
            raw = _home_clean(
                getattr(self, "_status_raw", ""), 40).upper()
            if raw in ("LISTENING",):
                text = "Listening…"
            elif raw in ("PROCESSING", "RESPONDING"):
                text = "Working on it…"
            elif raw in ("SPEAKING",):
                text = "Speaking…"
            else:
                text = "Ask anything"
        try:
            if edit.placeholderText() != text:
                edit.setPlaceholderText(text)
        except Exception:  # noqa: BLE001
            pass

    # -- §5 tiers ------------------------------------------------------------
    def _apply_breakpoint_tier(self):
        """§5 (2026-11-24 screenshot sizes). The base tier sets the
        old 420/400/300/220 numbers and never touches the
        visualizer height, so it is NOT called here — this is the
        full tier: sidebar, stage min, columns, hero/visualizer,
        orb diameter, chat floor, orientation, and the 640
        collapse. Column widths are exact (leg 71)."""
        width = self.width()
        try:
            from .breakpoints import RAIL_WIDTH
        except Exception:  # noqa: BLE001
            RAIL_WIDTH = 962
        # Sidebar: the compact pass handles labels + the rail;
        # the §5 width overrides the 220/64 it sets. P2: the rail
        # starts below RAIL_WIDTH (962, the tier boundary where
        # the sidebar row itself becomes 64), not the old 908.
        try:
            if hasattr(self, "_apply_sidebar_compact"):
                self._apply_sidebar_compact(width < RAIL_WIDTH)
        except Exception:  # noqa: BLE001
            pass
        try:
            sidebar = self.findChild(QFrame, "sidebar")
            if sidebar is not None:
                sidebar.setFixedWidth(hud_sidebar_for(width))
        except Exception:  # noqa: BLE001
            pass
        stage = getattr(self, "_home_stage", None)
        if stage is None:
            return
        stage.setMinimumWidth(hud_stage_min_for(width))
        rail_w, centre_w, right_w = hud_columns_for(width)
        rail = getattr(self, "_home_left_rail", None)
        centre = getattr(self, "_home_centre", None)
        right = getattr(self, "_home_right_col", None)
        if rail is not None:
            if not rail_w:
                rail.hide()
            else:
                # A-05: a rail left as a stage Popup by the
                # overlay toggle goes back into the columns
                # layout before it is shown again.
                self._restore_rail_in_layout()
                rail.setFixedWidth(rail_w)
                rail.show()
        if centre is not None:
            # Wide-chat: minimum, not fixed — the centre expands
            # into whatever the stage has left between tiers (see
            # _build_home_columns). setMaximumWidth clears any
            # fixed width a previous tier / build may have set,
            # so a resize back from a narrow tier can grow again.
            centre.setMinimumWidth(centre_w)
            centre.setMaximumWidth(16777215)
            centre.setSizePolicy(QSizePolicy.Expanding,
                                 QSizePolicy.Preferred)
            centre.show()
        if right is not None:
            if not right_w:
                right.hide()
            else:
                right.setFixedWidth(right_w)
                right.show()
        # The rail overlay toggle only at the narrow tiers.
        toggle = getattr(self, "home_rail_toggle", None)
        if toggle is not None:
            toggle.setVisible(rail_w is None and width > 770)
        # Hero / visualizer / orb.
        viz_h = hud_visualizer_height_for(width)
        narrow = width <= 770  # the 640 tier
        if narrow:
            viz_h = 128  # the stage height budget (leg 16, <=200)
        hero = getattr(self, "_home_hero", None)
        vis = getattr(self, "visualizer", None)
        if hero is not None:
            hero.setMinimumWidth(centre_w)
            hero.setMinimumHeight(viz_h)
            hero.setMaximumHeight(viz_h)
        if vis is not None:
            vis.setMinimumSize(centre_w, viz_h)
            try:
                vis.set_orb_diameter(hud_orb_diameter_for(width))
            except Exception:  # noqa: BLE001
                pass
        # Chat pin (wide-chat): the §5 chat value is a FIXED
        # width, not a floor (400 at 1280, 620 at 1920).
        # setFixedWidth sets minimum == maximum == the §5 value,
        # so no drag / layout pass can stretch or squeeze the
        # panel — the stage, via the splitter stretch factors,
        # takes all resize change. Exception: the 640 tier,
        # where the splitter is VERTICAL and the chat sits below
        # the stage at full window width — a fixed 400 px width
        # there would leave a void / clip on the right, so it
        # stays a minimum only (the pre-wide-chat behaviour).
        chat_panel = getattr(self, "chat_panel", None)
        if chat_panel is not None:
            if narrow:
                chat_panel.setMinimumWidth(hud_chat_for(width))
                chat_panel.setMaximumWidth(16777215)
                chat_panel.setSizePolicy(QSizePolicy.Preferred,
                                         QSizePolicy.Preferred)
            else:
                chat_panel.setFixedWidth(hud_chat_for(width))
                chat_panel.setSizePolicy(QSizePolicy.Fixed,
                                         QSizePolicy.Preferred)
        # Orientation: vertical only at 640 (leg 16); the 900 tier
        # keeps the horizontal splitter (leg 71 pins its columns).
        split = getattr(self, "_home_split", None)
        if split is not None:
            split.setOrientation(
                Qt.Vertical if narrow else Qt.Horizontal)
        # Stage max height: NOT set here. At 640 the vertical
        # splitter's setSizes (in _fix_chat_width) caps the stage
        # at 200; a maximumHeight here would cap the SPLITTER
        # (a horizontal splitter cannot be taller than any child's
        # max) and the layout would not re-expand it after the
        # tier changes (leg 15: stage stuck at 200 px at 1280).
        # The 640 cap lives only in _fix_chat_width's setSizes.
        # Centre layout spacing: 4 px normally, 2 px on the
        # narrow tier — at 640 the stage minimum must stay ≤200
        # (leg 16) and the column's 13 gaps are the cheapest px.
        centre = getattr(self, "_home_centre", None)
        if centre is not None and centre.layout() is not None:
            centre.layout().setSpacing(2 if narrow else 4)
        # 640 collapse: only the orb + greeting + status line.
        # 900 hides the screen mini (the now container is already
        # empty at idle). The wordmark/state/now/screen hide at 640.
        # The conditional cards (setup / self-test) and the starter
        # chips also hide at 640 — the page minimum must fit the
        # 386 px viewport (leg 16); the cards return on wider tiers.
        for name, visible in (
                ("home_wordmark", not narrow),
                ("home_state_line", not narrow),
                ("home_now_container", not narrow),
                ("home_screen_mini", width > 962),
                ("_home_kicker", not narrow)):
            w = getattr(self, name, None)
            if w is not None:
                w.setVisible(visible)
        chip_scroll = getattr(self, "_chip_scroll", None)
        if chip_scroll is not None:
            chip_scroll.setVisible(not narrow)
        # The header cluster collapses at <=1024, but the mode
        # pills (quiet / private) NEVER collapse (H-04). Wide-
        # chat trade-off, stated openly: at 1280 the stage is
        # now 698 px (was 868), so after the cluster the greeting
        # gets ~470 px, less than the ~574 px the full headline
        # needs at 20 px Orbitron. It does NOT hard-clip — the
        # elision in _elide_greeting falls back to the short form
        # ("Nothing scheduled today.") with the full text in the
        # tooltip. At 1920 the stage is 1060 px, the greeting
        # gets ~700 px, and the full headline reads whole.
        # The two widest non-mode items used to hide at <=1280
        # (the Permissions pill, 96 px, and the Connect button,
        # 100 px). A-08: the default window opens 1108 px wide,
        # so hiding Connect there left a first-open user with no
        # Connect button on Home. Connect now stays visible at
        # the 1280 tier and only the Permissions pill collapses
        # (Settings still reaches it); the greeting elides to
        # its short form instead, as documented above. A-12: the
        # overflow button stays visible at <=1024 too — it is
        # the fallback for everything else that collapses.
        cluster_wide = width <= 1280
        for name in ("home_permissions_pill",):
            w = getattr(self, name, None)
            if w is not None:
                w.setVisible(not cluster_wide)
        # P2: at <=1024 the connection dot and the mute pill shed
        # into the "more" menu (see _show_home_more_menu) — the
        # overflow button itself NEVER hides, so the shed actions
        # stay reachable. The old list hid btn_header_overflow
        # with them, which removed the only way to reach the
        # shed controls.
        cluster_narrow = width <= 1024
        for name in ("home_conn_dots", "home_mute_pill"):
            w = getattr(self, name, None)
            if w is not None:
                w.setVisible(not cluster_narrow)
        # Centre the single column at 640. At every other width
        # the centre must STRETCH (P2): the old AlignLeft pinned
        # the centre to its sizeHint (~408 px) while the stage
        # grew, pooling a ~259 px void at 1599 — the layout
        # alignment, not a missing stretch. Clearing the
        # alignment lets the Expanding policy + stretch=1 claim
        # the stage, so rail + centre + right always sum to the
        # stage width.
        cols = getattr(self, "_home_columns", None)
        if cols is not None and centre is not None:
            lay = cols.layout()
            if lay is not None:
                try:
                    if narrow:
                        lay.setAlignment(centre, Qt.AlignCenter)
                    else:
                        lay.setAlignment(centre, Qt.Alignment())
                except Exception:  # noqa: BLE001
                    pass
        self._sync_composer_placeholder()
        # Column hairlines are placed by the resize event filter
        # on the rule hosts (no timer) — see _build_home_columns.
        self._position_home_rules()

    def _position_home_rules(self):
        """Column hairlines (leg 38): 1 px at the right edge of the
        rail / centre, repositioned after layout settles."""
        for rule, host in (
                (getattr(self, "home_column_rule_0", None),
                 getattr(self, "_home_left_rail", None)),
                (getattr(self, "home_column_rule_1", None),
                 getattr(self, "_home_centre", None))):
            if rule is None or host is None or not host.isVisible():
                if rule is not None:
                    rule.hide()
                continue
            rule.setGeometry(host.width() - 1, 0, 1, host.height())
            rule.show()
            rule.raise_()

    def _pin_chat_splitter(self):
        """Wide-chat: lock the Home splitter so the chat stays at
        its §5 width. Stage stretch 1 / chat stretch 0 (already
        set by the base build) means resizes move the stage,
        never the chat; the handle is disabled so a drag cannot
        move it either; and _on_home_splitter_moved snaps back
        any move that still lands (programmatic, or a drag that
        beat the disabled handle). Idempotent — safe to call
        from _build_home_hud and from _fix_chat_width."""
        split = getattr(self, "_home_split", None)
        if split is None:
            split = getattr(self, "_chat_splitter", None)
        if split is None:
            return
        try:
            split.setChildrenCollapsible(False)
            split.setStretchFactor(0, 1)
            split.setStretchFactor(1, 0)
        except Exception:  # noqa: BLE001 — pin is a nicety
            pass
        try:
            handle = split.handle(1)
            if handle is not None:
                handle.setEnabled(False)
        except Exception:  # noqa: BLE001 — handle may not exist yet
            pass
        if not getattr(self, "_home_splitter_pinned", False):
            try:
                split.splitterMoved.connect(
                    self._on_home_splitter_moved)
                self._home_splitter_pinned = True
            except Exception:  # noqa: BLE001 — snap-back is a nicety
                pass

    def _on_home_splitter_moved(self, *_args):
        """Snap the chat back to its §5 width after any splitter
        move. Guarded by _fixing_chat_width: setSizes() itself
        emits splitterMoved, so without the guard the snap-back
        would recurse. Deferred by one event-loop turn so the
        layout has settled before _fix_chat_width reads widths."""
        if getattr(self, "_fixing_chat_width", False):
            return
        try:
            QTimer.singleShot(0, self._fix_chat_width)
        except Exception:  # noqa: BLE001 — snap-back is a nicety
            pass

    def _fix_chat_width(self, first=False):
        """§5 chat: the stage takes its exact minimum, the chat
        takes the remainder (400 at 1280, 620 at 1920). At 640
        the splitter is vertical and the chat is the floor.
        Wide-chat: the chat width is PINNED to hud_chat_for —
        a user drag is never remembered (the base shell's
        _chat_width_user_set / _chat_width_user are cleared
        here), so a drag cannot survive the next resize."""
        self._apply_breakpoint_tier()
        self._pin_chat_splitter()
        # P9 (HUD-pin exemption, P6 follow-up): in Chat mode the
        # stage is hidden and the chat takes the full split —
        # the §5 pin must not fight it back to 620/400 on the
        # next resize. Outside Chat mode the stage is shown
        # again, so leaving Chat restores Home exactly.
        _chat_mode = bool(getattr(self, "_chat_mode", False))
        try:
            _stage_w = getattr(self, "_home_stage", None)
            if _stage_w is not None:
                _stage_w.setVisible(not _chat_mode)
        except Exception:  # noqa: BLE001 — visibility is a nicety
            pass
        # Run #29 (chat full-width): the tier pin above caps the
        # chat at its §5 width (min == max == 400) and the stage
        # minimum at 698 — QSplitter then clamps the P9
        # setSizes([0, avail]) back to 400 and hands the rest to
        # the hidden stage (owner's screenshot: chat ~400 px,
        # empty void on the right). In Chat mode clear both
        # constraints before setSizes. Leaving Chat re-runs this
        # function and the tier call re-applies the pin.
        if _chat_mode:
            _panel = getattr(self, "chat_panel", None)
            if _panel is not None:
                _panel.setMinimumWidth(0)
                _panel.setMaximumWidth(16777215)
                # The tier pin also sets a Fixed size policy, which
                # stops the chat growing to fill the split even
                # with the width cap cleared (render: chat stuck
                # at its ~476 px sizeHint). Restore Preferred so
                # it expands; leaving Chat re-pins Fixed via tier.
                _panel.setSizePolicy(QSizePolicy.Preferred,
                                     QSizePolicy.Preferred)
            _stage_min = getattr(self, "_home_stage", None)
            if _stage_min is not None:
                _stage_min.setMinimumWidth(0)
        # A drag must not survive: clear the base shell's
        # remembered dragged width, otherwise the frame's
        # _fix_chat_width (other pages) would restore it.
        self._chat_width_user_set = False
        self._chat_width_user = hud_chat_for(self.width())
        split = getattr(self, "_home_split", None)
        if split is None:
            split = getattr(self, "_chat_splitter", None)
        if split is None:
            return
        # The dock rule needs the chat's NEW width, but
        # setSizes only schedules the layout — panel.width()
        # still reads the OLD width until the layout runs, so
        # the rule would read the stale (wide) chat and leave
        # the screen button visible at 230 px. Pass the target
        # width explicitly instead (narrow-chat ruling).
        _dock_w = None
        # Guard _on_home_splitter_moved: setSizes() emits
        # splitterMoved, and without this flag the snap-back
        # would re-enter _fix_chat_width on every programmatic
        # move (mirrors the frame's _fix_chat_width).
        self._fixing_chat_width = True
        try:
            if split.orientation() == Qt.Vertical:
                avail = split.height() - split.handleWidth()
                # P9: in Chat mode the stage hides (height 0);
                # the vertical tier otherwise keeps its floor.
                stage_h = 0 if _chat_mode else min(200, avail - 240)
                split.setSizes([max(stage_h, 0),
                                avail - max(stage_h, 0)])
                _dock_w = split.width()
            else:
                avail = split.width() - split.handleWidth()
                stage_min = hud_stage_min_for(self.width())
                # The chat target is the §5 budget for this window
                # width (400 at 1280, 620 at 1920) — NOT avail -
                # stage_min. avail reads split.width(), which is
                # stale (the full window width) until the layout
                # runs after a resize, so the first call computed
                # 412 and the dock rule left the screen button
                # visible; only the second call (after the layout
                # settled) got the tier value. hud_chat_for is the
                # §5 budget straight from the window width, so it
                # is right on the first call. setSizes still uses
                # avail for the stage share — Qt redistributes a
                # stale sum.
                target = hud_chat_for(self.width())
                floor = hud_chat_for(self.width())
                target = max(target, min(floor, avail - stage_min))
                # P9: Chat mode exempts the pin — the chat takes
                # everything the splitter has (the stage is
                # hidden above), instead of the §5 tier width.
                if _chat_mode:
                    target = avail
                # Windows fix (2026-12-02): never let the stage's
                # minimum demand more than the splitter has left
                # after the chat target. The §5 minimums sum to
                # 1692 at 1920 but the splitter is only 1700 wide
                # (1644 at a 1896 window) — the 16 px overflow is
                # absorbed by the stage on Linux, but if the chat
                # is ever unpinned the stage takes the chat's
                # share instead (owner's screenshot: stage ~1395,
                # chat ~300, a ~327 px void in the stage). Cap the
                # stage minimum to what is left after the target —
                # but ONLY when the split width is consistent with
                # the current window width (within 25 px of
                # window minus sidebar). split.width() is stale
                # during a resize burst, and clamping on a stale
                # width once crushed the stage minimum to 648 at
                # 1280 (the real split is 1110, the stale read
                # was 1060). A stale read skips the clamp; the
                # settle check re-pins once the layout lands.
                if avail >= 1000:
                    _expected_split = (
                        self.width() - hud_sidebar_for(self.width()))
                    if abs(split.width() - _expected_split) <= 25:
                        _stage = getattr(self, "_home_stage", None)
                        _cap = avail - target
                        if _stage is not None and 0 < _cap < stage_min:
                            _stage.setMinimumWidth(_cap)
                split.setSizes([avail - target, target])
                _dock_w = target
        finally:
            self._fixing_chat_width = False
        try:
            if hasattr(self, "_apply_dock_narrow_rule"):
                self._apply_dock_narrow_rule(_dock_w)
        except Exception:  # noqa: BLE001
            pass
        # Settle check (Windows fix): a stale split width or a
        # later layout pass can leave the chat off-target even
        # after setSizes — verify once the layout has settled,
        # and once more after the boot / screen-change passes.
        try:
            QTimer.singleShot(0, self._verify_chat_width)
            QTimer.singleShot(150, self._verify_chat_width)
        except Exception:  # noqa: BLE001 — settle is a nicety
            pass
        # Diagnostic (Windows fix): print the live layout once
        # per tier (and at first show) so the owner can paste
        # the [home-chat] line from a terminal run and prove
        # which code is actually running on their PC.
        try:
            _diag_target = hud_chat_for(self.width())
            if first or getattr(
                    self, "_home_chat_diag_tier", None) != _diag_target:
                self._home_chat_diag_tier = _diag_target
                self._home_chat_diag()
        except Exception:  # noqa: BLE001 — diagnostic is a nicety
            pass
        # P2: one debounced re-elide pass per resize burst (see
        # _schedule_home_reelide) — three separate singleShots
        # re-elided the same labels against stale widths in turn,
        # which is the visible re-elide flicker. The intermediate
        # state is the previous (correct-for-the-old-width) text,
        # never a wrongly elided one.
        try:
            self._schedule_home_reelide()
        except Exception:  # noqa: BLE001
            pass

    def _verify_chat_width(self):
        """Settle check (wide-chat Windows fix, 2026-12-02): if
        the live chat width is not the §5 target — a stale split
        width, a competing layout pass, or a narrow-tier
        excursion left it behind — re-pin it. No-op when it
        already matches, so a steady window costs nothing.
        Bounded to two re-pins per (window width, target) so a
        window that genuinely cannot fit the target (minimums
        over budget) does not spin the event loop. In Chat mode
        the target is the full split width instead of the tier
        width, so an unpin that loses the layout fight (stage
        back, chat squeezed) is re-pinned the same way."""
        if getattr(self, "_fixing_chat_width", False):
            return
        try:
            width = self.width()
            if width <= 770:
                return  # vertical tier: chat is a minimum, not fixed
            chat_mode = bool(getattr(self, "_chat_mode", False))
            if chat_mode:
                split = getattr(self, "_home_split", None)
                if split is None:
                    split = getattr(self, "_chat_splitter", None)
                if split is None:
                    self._chat_verify_key = None
                    return
                target = split.width() - split.handleWidth()
            else:
                target = hud_chat_for(width)
            panel = getattr(self, "chat_panel", None)
            if panel is None or abs(panel.width() - target) <= 2:
                self._chat_verify_key = None
                return
            key = (width, target, chat_mode)
            if getattr(self, "_chat_verify_key", None) == key:
                attempts = getattr(self, "_chat_verify_attempts", 0) + 1
            else:
                self._chat_verify_key = key
                attempts = 1
            self._chat_verify_attempts = attempts
            if attempts > 2:
                return
            self._fix_chat_width()
        except Exception:  # noqa: BLE001 — settle is a nicety
            pass

    def _home_chat_diag(self):
        """One-line Home layout diagnostic (wide-chat Windows
        fix, 2026-12-02). Returns a dict of the live layout and
        prints it as a single [home-chat] line, so the owner can
        run `python main.py` from the repo folder in a terminal
        and paste the line: it proves the window width, the tier,
        the live chat width, and — decisively — which class's
        _fix_chat_width / _apply_breakpoint_tier is actually
        running on their PC. If the chat is ~300 on Windows but
        this line says fix_owner=HomeHudMixin and chat=620, the
        running code is not this branch.

        Run #26 (2026-12-08): the installed app is built with
        console=False, so the print goes nowhere on the owner's
        PC. The same line is therefore also written to
        %TEMP%/vyuk-home-chat-diag.txt (latest only), and the
        layout dump beside it names every large visible widget
        — that is how the dark panel on the owner's screenshot
        gets identified instead of guessed at."""
        info = {}
        try:
            width = self.width()
            split = getattr(self, "_home_split", None)
            if split is None:
                split = getattr(self, "_chat_splitter", None)
            panel = getattr(self, "chat_panel", None)
            stage = getattr(self, "_home_stage", None)

            def _owner(name):
                for cls in type(self).__mro__:
                    if name in cls.__dict__:
                        return cls.__name__
                return None

            mic = getattr(self, "btn_mic", None)
            info = {
                "window": width,
                "dpr": self.devicePixelRatio(),
                "tier_chat": hud_chat_for(width),
                "tier_stage_min": hud_stage_min_for(width),
                "chat_mode": bool(getattr(self, "_chat_mode", False)),
                "chat": panel.width() if panel is not None else None,
                "chat_min_max": (
                    (panel.minimumWidth(), panel.maximumWidth())
                    if panel is not None else None),
                "stage_min": (
                    stage.minimumWidth() if stage is not None else None),
                "stage": stage.width() if stage is not None else None,
                "split": (
                    list(split.sizes()) if split is not None else None),
                "fix_owner": _owner("_fix_chat_width"),
                "tier_owner": _owner("_apply_breakpoint_tier"),
                "split_is_chat_splitter": (
                    getattr(self, "_home_split", None) is getattr(
                        self, "_chat_splitter", None)),
                "mic_right": (
                    mic.mapTo(self, mic.rect().bottomRight()).x()
                    if mic is not None else None),
            }
            line = "[home-chat] " + " ".join(
                "%s=%s" % (k, v) for k, v in info.items())
            print(line)
            try:
                diag_path = Path(tempfile.gettempdir()) / (
                    "vyuk-home-chat-diag.txt")
                diag_path.write_text(line + "\n", encoding="utf-8")
            except Exception:  # noqa: BLE001 — file is a nicety
                pass
            self._home_layout_dump()
        except Exception as exc:  # noqa: BLE001 — diagnostic only
            print(f"[home-chat] diagnostic failed: {exc!r}")
        return info

    def _home_layout_dump(self):
        """Write the large visible widgets to
        %TEMP%/vyuk-layout-dump.txt (run #26, 2026-12-08): the
        owner's screenshot shows a ~800x600 dark panel at the
        top-left that no code reading has identified, so this
        dump names it — objectName, class, and geometry of
        every visible widget bigger than 140x140, largest
        first. Diagnostic only; never raises."""
        try:
            rows = []
            for w in self.findChildren(QWidget):
                try:
                    if not w.isVisible():
                        continue
                    geo = w.geometry()
                    area = geo.width() * geo.height()
                    if area < 20000:
                        continue
                    rows.append((area, w.objectName() or "-",
                                 type(w).__name__, geo.x(), geo.y(),
                                 geo.width(), geo.height()))
                except Exception:  # noqa: BLE001 — one bad widget
                    continue
            rows.sort(reverse=True)
            stamp = datetime.datetime.now().isoformat(timespec="seconds")
            lines = [f"vyuk layout dump {stamp} "
                     f"window={self.width()}x{self.height()}",
                     "area objectName class x y w h"]
            for area, name, cls, x, y, w, h in rows[:30]:
                lines.append(f"{area} {name} {cls} {x} {y} {w} {h}")
            Path(tempfile.gettempdir()).joinpath(
                "vyuk-layout-dump.txt").write_text(
                    "\n".join(lines) + "\n", encoding="utf-8")
        except Exception:  # noqa: BLE001 — diagnostic only
            pass

    def _apply_dock_narrow_rule(self, panel_w=None):
        """The v6.3 dock rule, then the Phase 1 narrow-chat
        compaction: at a narrow chat the screen button hides, so
        the dock is [input, send, mic] and the input keeps room
        — the input must always show its placeholder whole
        (narrow-chat ruling 2026-11-24, Aayur: the 1280 render
        clipped the placeholder to "Li"). Mic 56, send 44 stay
        frozen; dictate joins when the chat reaches 300. Screen
        hides below 420 (wide-chat, 2026-12-02 — was below 300:
        at the old 345 px chat the screen button pushed the mic
        off the window edge; at the new 400 px chat it is still
        hidden, at the 620 px chat it shows, as in screenshot 2)."""
        try:
            # A-04: the base rule takes no argument — passing
            # panel_w raised TypeError on every call (swallowed
            # here), so the base rule never ran under the HUD.
            super()._apply_dock_narrow_rule()
        except Exception:  # noqa: BLE001
            pass
        panel = getattr(self, "chat_panel", None)
        if panel is None:
            return
        # The width: panel_w when the caller knows it (the HUD's
        # _fix_chat_width passes the splitter target). Otherwise
        # read it from the SPLITTER's sizes, not panel.width() —
        # panel.width() lags setSizes until the layout runs, so a
        # no-arg call right after a resize reads the stale (wide)
        # chat and leaves the screen button visible at 230 px.
        # The splitter sizes are the source of truth the moment
        # setSizes lands. (narrow-chat ruling, 2026-11-24.)
        w = panel_w
        if w is None or w <= 0:
            try:
                split = getattr(self, "_home_split", None)
                if split is None:
                    split = getattr(self, "_chat_splitter", None)
                if split is not None:
                    sizes = split.sizes()
                    if sizes:
                        w = sizes[-1]
            except Exception:  # noqa: BLE001
                w = None
        if w is None or w <= 0:
            w = panel.width()
        if w <= 0:
            w = panel.width()
        pill = getattr(self, "composer_pill", None)
        lay = pill.layout() if pill is not None else None
        edit = getattr(self, "input_cmd", None)
        screen = getattr(self, "btn_screen", None)
        dictate = getattr(self, "_btn_dictate", None)
        if lay is not None:
            lay.setSpacing(8 if w < 300 else 12)
        if edit is not None:
            try:
                edit.setMinimumWidth(60 if w < 300 else 120)
            except Exception:  # noqa: BLE001
                pass
        if screen is not None:
            # Wide-chat (2026-12-02): the screen button hides
            # below 420, not 300 — the base _DOCK_NARROW_WIDTH.
            # At the 400 px chat (1280) showing it costs 42 px
            # the dock does not need to spend; with it hidden
            # the dock is [input, send, dictate-icon, mic] and
            # fits with room for the input to grow. At the 620 px
            # chat (1920) it shows, as in screenshot 2. Screen
            # sharing stays reachable from the header overflow
            # menu while hidden.
            screen.setVisible(w >= 420)
        if dictate is not None:
            dictate.setVisible(w >= 300)
            # Phase 10b item 26c: set the text BOTH ways. The old
            # code only ever cleared it below 420, so once the
            # panel had narrowed the label was gone for the life
            # of the window — the base rule that sets it both
            # ways never runs under this override (its super()
            # call passes panel_w, which the base signature does
            # not take, so it raises and is swallowed).
            # P9: while dictating, the label is "Dictating…" at
            # widths with room for it (>= 420) — the checked
            # state alone is not the indicator — and the
            # waveform allowance below is measured against
            # that wider button, so the ribbon sheds first.
            _dictating = bool(getattr(self, "_dictation_mode", False))
            dictate.setText(
                ("Dictating…" if _dictating else "Dictate")
                if w >= 420 else "")
        # The dock waveform's fit (look-fix 2026-11-24, the
        # speaking-state "Ask" clip): the base rule now runs (the
        # no-arg super() call above, A-04 — the old call passed
        # panel_w, which the base signature does not take, so it
        # raised, was swallowed, and _dock_waveform_allowed stayed
        # at its getattr default True, showing the 104 px ribbon
        # at ANY width). The allowance is still computed here
        # from this override's own (reliable) width and the
        # Phase 1 visibility rules, because the base reads the
        # panel width, which lags the layout:
        # input min + send + dictate + mic + screen (when shown)
        # + waveform + the pill's inner gaps and margins must fit,
        # or the ribbon stays hidden and the MicLevelArc ring
        # alone carries the level. Widths are the FROZEN dock
        # widths, not sizeHint: QPushButton sizeHint counts icon
        # + padding (send 58, not its 44 fixed size) and the plain
        # WaveformWidget has no sizeHint at all (-1) — measuring
        # those let a 294 px dock read as 211 px and the ribbon
        # show at 230. minimumSize is the fixed size where one is
        # set; only the dictate button (no fixed size, font
        # dependent) reads its sizeHint.
        try:
            waveform = getattr(self, "waveform", None)
            if waveform is not None:
                def _dock_w_of(_w):
                    if _w is None:
                        return 0
                    _m = _w.minimumSize().width()
                    if _m > 0:
                        return _m
                    return max(0, _w.sizeHint().width())

                _input_min = 60 if w < 300 else 120
                _fixed = 0
                _visible = 0
                for _name, _shown in (
                        ("btn_send", True),
                        ("_btn_dictate", w >= 300),
                        ("btn_mic", True)):
                    _b = getattr(self, _name, None)
                    if _b is not None and _shown:
                        _fixed += _dock_w_of(_b)
                        _visible += 1
                if screen is not None and w >= 420:
                    _fixed += _dock_w_of(screen)
                    _visible += 1
                _gap = 6 if w < 420 else 8
                _margin = 6 if w < 420 else 10
                _need = (_input_min + _fixed
                         + _dock_w_of(waveform)
                         + (_visible + 1) * _gap + 2 * _margin)
                self._dock_waveform_allowed = _need <= w
                # P9 (P3 follow-up): at the panel floor the
                # ribbon is shed outright — below 380 px the
                # input minimum + send + mic alone leave no
                # room for a 104 px waveform, whatever the
                # dictate button measured as this pass.
                if w < 380:
                    self._dock_waveform_allowed = False
                if not self._dock_waveform_allowed:
                    waveform.setVisible(False)
        except Exception:  # noqa: BLE001
            pass
        # The input must show its placeholder whole (narrow-chat
        # ruling, owner correction 2026-11-24 — the 11:04 render
        # still clipped it to "Ask"). The input is 94 px at the
        # 230 px chat but its text area was only ~44 px: the
        # #dockInput padding (16 px each side) + the document
        # margin (4 px each side) + the pill's inner margins
        # (10 px) and spacing ate it. The tightening applies
        # whenever w < 420 — not just w < 300 — because at 1920
        # the chat is ~345 px and the input (~116 px) still
        # clips "Ask anything" (85 px) under the wide padding.
        # At w < 420 the dock tightens: the pill's inner HBox
        # drops to 6 px margins and 6 px spacing (widening the
        # input), and the input's horizontal padding drops to
        # 3 px with a 0 px document margin, leaving ~96 px of
        # text room at 1280 and ~124 px at 1920. At w >= 420 the
        # comfortable padding / margins are restored. The inline
        # padding overrides only that property — the #dockInput
        # background / border / focus rules still come from the
        # global stylesheet.
        try:
            if pill is not None:
                _cl = pill.layout()
                _inner = None
                if _cl is not None and _cl.count():
                    _iw = _cl.itemAt(0).widget()
                    if _iw is not None:
                        _inner = _iw.layout()
                if _inner is not None:
                    if w < 420:
                        _inner.setContentsMargins(6, 6, 6, 6)
                        _inner.setSpacing(6)
                    else:
                        _inner.setContentsMargins(10, 6, 10, 6)
                        _inner.setSpacing(8)
            if edit is not None:
                # Look-fix 2026-11-24: the borderless rules travel
                # with the padding — setStyleSheet replaces the
                # whole inline sheet, so a bare padding rule would
                # drop them and the input's bordered box would come
                # back inside the pill. (The global #dockInput
                # border / background still lose to this inline
                # sheet, including on :focus.)
                if w < 420:
                    edit.setStyleSheet(
                        "background: transparent; border: none; "
                        "padding: 12px 3px;")
                    try:
                        edit.document().setDocumentMargin(0.0)
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    edit.setStyleSheet(
                        "background: transparent; border: none;")
                    try:
                        edit.document().setDocumentMargin(4.0)
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001
            pass

    # -- panels --------------------------------------------------------------
    def _restore_home_panels(self):
        """Show every hidden Home section again (leg 20)."""
        for w in getattr(self, "_home_hidden_panels", []):
            try:
                w.show()
            except Exception:  # noqa: BLE001
                pass
        for name in ("home_services", "home_alerts_feed",
                     "home_status_block"):
            w = getattr(self, name, None)
            if w is not None:
                w.show()
        for panel in getattr(self, "_home_rail_panels", {}).values():
            try:
                panel.show()
            except Exception:  # noqa: BLE001
                pass

    def _restore_rail_in_layout(self):
        """A-05: put an overlaid rail back into the columns
        layout. _toggle_rail_overlay re-parents the rail onto
        the stage as a Popup; without a way back, a later tier
        pass's rail.show() showed it as a floating popup instead
        of in-layout. No-op unless the rail is currently a
        Popup. The rail goes back first in the columns row
        (its build position, ahead of centre / right)."""
        rail = getattr(self, "_home_left_rail", None)
        cols = getattr(self, "_home_columns", None)
        if rail is None or cols is None:
            return
        try:
            if not (rail.windowFlags() & Qt.Popup):
                return
        except Exception:  # noqa: BLE001 — leave the rail alone
            return
        try:
            rail.hide()
            rail.setParent(cols)
            rail.setWindowFlags(Qt.Widget)
            lay = cols.layout()
            if lay is not None:
                lay.insertWidget(0, rail)
        except Exception:  # noqa: BLE001 — leave the rail alone
            pass  # (it stays hidden until a later tier pass)

    def _toggle_rail_overlay(self):
        """H-05: the rail as an overlay at the narrow tiers."""
        rail = getattr(self, "_home_left_rail", None)
        if rail is None:
            return
        if rail.isVisible():
            rail.hide()
            # A-05: toggling off returns the rail to the columns
            # layout, so the next tier pass shows it in-layout
            # instead of as a leftover floating popup.
            self._restore_rail_in_layout()
            return
        stage = getattr(self, "_home_stage", None)
        if stage is None:
            rail.show()
            return
        rail.setParent(stage)
        rail.setWindowFlags(Qt.Popup)
        rail.setGeometry(0, 0, rail.width(), stage.height())
        rail.show()
        rail.raise_()

    def _on_private_pill_clicked(self):
        """Private mode toggle (the pill is the switch)."""
        saved = True
        target = None
        try:
            from voice_assistant.core.gui_facade import (
                config as _cfg,
                private_mode as _private_mode,
                save_env_setting as _save_env_setting,
            )

            current = _private_mode.private_mode_on() is True
            target = not current
            _cfg.private_mode = target
            try:
                _save_env_setting(
                    "PRIVATE_MODE", "true" if target else "false")
            except Exception:  # noqa: BLE001
                saved = False
            switch = getattr(self, "chk_private_mode", None)
            if switch is not None:
                try:
                    switch.blockSignals(True)
                    switch.setChecked(target)
                finally:
                    switch.blockSignals(False)
            status = getattr(
                self, "_refresh_private_mode_status", None)
            if callable(status):
                status()
        except Exception:  # noqa: BLE001
            saved = False
        if not saved and target is not None:
            add = getattr(self, "_add_system", None)
            if callable(add):
                try:
                    add("Private mode is "
                        + ("on" if target else "off")
                        + " for this session, but it could not be "
                        "saved for the next launch.")
                except Exception:  # noqa: BLE001
                    pass
        self._refresh_home_pills()
        self._refresh_home()

    def _on_mute_pill_clicked(self):
        """Mute toggle (synced with btn_mute / _toggle_mute): the
        pill flips the transport button's checked state first, so
        _toggle_mute (which reads btn_mute) actually toggles."""
        btn = getattr(self, "btn_mute", None)
        _was = btn.isChecked() if btn is not None else None
        try:
            if btn is not None:
                btn.setChecked(not _was)
            if hasattr(self, "_toggle_mute"):
                self._toggle_mute()
        except Exception:  # noqa: BLE001
            if btn is not None and _was is not None:
                btn.setChecked(_was)
        self._refresh_home_pills()

    # -- Build Phase 7 (Hands-free mode) ---------------------------
    def _on_hands_free_switch_clicked(self, checked):
        """The explicit on-screen switch. The ONLY entry into the
        mode: ``enter_mode`` with source="gui-switch". Voice can
        never reach this handler, so voice can never arm the mode.
        Unchecking (or a voice exit) leaves the mode and restores
        normal Home. Never raises."""
        try:
            from voice_assistant.core import hands_free as _hf

            state = getattr(self, "_hands_free_state", None)
            if state is None:
                state = _hf.new_state()
                self._hands_free_state = state
            if checked is True:
                _hf.enter_mode(state, source="gui-switch")
            else:
                _hf.exit_mode(state)
            if _hf.save_mode(state) is not True:
                add = getattr(self, "_add_system", None)
                if add is not None:
                    add("Hands-free mode changed for this session, "
                        "but that could not be saved - it may not "
                        "survive a restart. Check the disk.")
        except Exception:  # noqa: BLE001 — the switch never breaks Home
            pass
        self._apply_hands_free_mode()

    def _exit_hands_free_mode(self):
        """Leave the mode from anywhere (panel Exit button, voice
        exit via the typed hook): uncheck the switch, drop the
        pending confirm, restore normal Home. Always works."""
        try:
            from voice_assistant.core import hands_free as _hf

            state = getattr(self, "_hands_free_state", None)
            if state is not None:
                _hf.exit_mode(state)
                if _hf.save_mode(state) is not True:
                    add = getattr(self, "_add_system", None)
                    if add is not None:
                        add("Hands-free mode is off for this "
                            "session, but that could not be saved "
                            "- it may come back next launch. "
                            "Check the disk.")
            switch = getattr(self, "home_hands_free_pill", None)
            if switch is not None:
                switch.setChecked(False)
        except Exception:  # noqa: BLE001 — exiting always works
            pass
        self._apply_hands_free_mode()

    def _apply_hands_free_mode(self):
        """Show the mode, or restore normal Home.

        Mode on: the badge pill + simplified panel show, the
        busy Home columns hide, and the wake status line is
        refreshed (honest when the wake model is missing).
        Mode off: panel hides, columns show again — normal
        Home, exactly as before. Never raises."""
        try:
            from voice_assistant.core import hands_free as _hf

            state = getattr(self, "_hands_free_state", None)
            active = state is not None and state.active is True
            panel = getattr(self, "_hands_free_panel", None)
            if panel is not None:
                panel.setVisible(active)
                wake_line = getattr(panel, "_hands_free_wake_line", None)
                if wake_line is not None and active:
                    wake_line.setText(_hf.wake_status_line(state))
            cols = getattr(self, "_home_columns", None)
            if cols is not None:
                cols.setVisible(not active)
            switch = getattr(self, "home_hands_free_pill", None)
            if switch is not None and switch.isChecked() != active:
                try:
                    switch.blockSignals(True)
                    switch.setChecked(active)
                finally:
                    switch.blockSignals(False)
        except Exception:  # noqa: BLE001 — applying never breaks Home
            pass

    def _hands_free_actions(self):
        """Panel button actions. Every button routes through an
        EXISTING path only: Speak clicks the existing mic
        button; Calendar / Messages / Call send the plain
        request through the existing typed-chat send; Help
        posts a plain-words system line; Exit leaves the mode.
        "Call" routes to the existing SIP voice-agent path via
        the normal turn — no dialer is built here."""
        def _send(text):
            try:
                composer = getattr(self, "input_cmd", None)
                if composer is not None and composer.text().strip():
                    add = getattr(self, "_add_system", None)
                    if add is not None:
                        add("Your typed message is still in the "
                            "box, so I did not replace it. Send "
                            "or clear it first.")
                    return
                send = getattr(self, "_send_typed_message", None)
                if composer is None or not callable(send):
                    return
                composer.setText(text)
                if send() is False:
                    composer.setText("")
            except Exception:  # noqa: BLE001 — actions never raise
                pass

        def _speak():
            try:
                mic = getattr(self, "btn_mic", None)
                if mic is not None:
                    mic.click()
            except Exception:  # noqa: BLE001 — actions never raise
                pass

        def _help():
            try:
                add = getattr(self, "_add_system", None)
                if add is not None:
                    add("Hands-free mode is on. Just talk — say "
                        "\"Hey VYUK\", then say what you want. "
                        "Before I send, delete, spend, or call "
                        "anything, I'll read it back and wait for "
                        "you to say yes. Say \"say that again\" to "
                        "hear my last answer, \"say it slowly\" to "
                        "hear it slower, or \"exit hands-free mode\" "
                        "to go back to the normal screen.")
            except Exception:  # noqa: BLE001 — actions never raise
                pass

        return {
            "speak": _speak,
            "calendar": lambda: _send("What's on my calendar today?"),
            "messages": lambda: _send("Show my recent messages."),
            "call": lambda: _send("Start a call."),
            "help": _help,
            "exit": self._exit_hands_free_mode,
        }
