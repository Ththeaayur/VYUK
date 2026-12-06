"""Skills Galaxy container widget + skill detail card.

Split from gui/skills_galaxy.py (GUI split #5, move only).
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedLayout,
    QWidget,
)

from .design_system.cards import Card, Chip, LegendBar
from .design_system.palette import with_alpha
from .skills_galaxy_canvas2d import Galaxy2DCanvas
from .skills_galaxy_canvas3d import Galaxy3DWidget, _GL_AVAILABLE
from .skills_galaxy_data import GROUP_ORDER, GalaxyData, build_galaxy, group_color
from .style import BG, RADIUS_BTN
from .style_tokens import TYPE_BODY, TYPE_SECTION
from .style_tokens import MONO_FONT_STACK, first_font_family
from voice_assistant.core.gui_facade import qsettings_get, qsettings_set

# ---------------------------------------------------------------------------
# The container: hosts the 2D canvas and the 3D view behind
# "2D | 3D" chips, mirroring MemoryWebWidget's contract. The
# choice persists in QSettings ("skills/dimension"); selection
# and search sync across a swap so it feels like the same map,
# re-lit — not a reset.
# ---------------------------------------------------------------------------

class SkillsGalaxyWidget(QWidget):
    """The Skills Galaxy: every built-in tool as a star around
    its group hub, in 2D or 3D. Feed it declarations (plugin
    tools INCLUDED — they land in "More skills" through the
    group_for_name fallback, exactly like the list view) plus
    the friendly-name map."""

    skill_chosen = Signal(str)           # tool name
    selection_cleared = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(320, 360)
        # Without tracking, Qt drops no-button mouse-move events
        # addressed to this widget before its handlers ever see
        # them — and the relay below lives on those events.
        self.setMouseTracking(True)

        self._mode = "2d"
        self._mode_pending: str | None = None
        self._gl_unavailable = not _GL_AVAILABLE
        self._galaxy = GalaxyData()
        self._search_text = ""
        self._canvas = Galaxy2DCanvas(self)
        self._canvas.skill_chosen.connect(self.skill_chosen.emit)
        self._canvas.selection_cleared.connect(
            self.selection_cleared.emit)
        self._view3d = None
        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.addWidget(self._canvas)
        # Dimension chips, floating top-right (same chrome as the
        # Memory Web's, its own object name).
        self._chip_bar = QWidget(self)
        self._chip_bar.setObjectName("galaxyDimBar")
        self._apply_chip_bar_style(BG)
        bar_layout = QHBoxLayout(self._chip_bar)
        bar_layout.setContentsMargins(2, 2, 2, 2)
        bar_layout.setSpacing(2)
        self._btn_2d = QPushButton("2D")
        self._btn_2d.setObjectName("chipBtn")
        self._btn_2d.setCheckable(True)
        self._btn_2d.setChecked(True)
        self._btn_2d.clicked.connect(lambda: self._set_mode("2d"))
        bar_layout.addWidget(self._btn_2d)
        self._btn_3d = QPushButton("3D")
        self._btn_3d.setObjectName("chipBtn")
        self._btn_3d.setCheckable(True)
        self._btn_3d.clicked.connect(lambda: self._set_mode("3d"))
        bar_layout.addWidget(self._btn_3d)
        if self._gl_unavailable:
            self._disable_3d_chip()
        self._chip_bar.adjustSize()
        # P4 (§7 A16i): the legend/key on the graph itself — one
        # dot + label per group, bottom-left, floating over the
        # canvas (the chip bar holds the top-right). Group colours
        # come from the semantic palette (red only for danger).
        self._legend = LegendBar(
            [(group, group_color(group)) for group in GROUP_ORDER],
            parent=self)
        self._theme: dict | None = None
        persisted = str(qsettings_get("skills/dimension") or "2d").lower()
        if persisted == "3d" and not self._gl_unavailable:
            # GL needs a shown window — activate on first show.
            self._mode_pending = "3d"

    # ------------------------------------------------------------ chips/mode

    @property
    def dimension_mode(self) -> str:
        return self._mode

    def _disable_3d_chip(self):
        self._btn_3d.setEnabled(False)
        self._btn_3d.setToolTip("3D needs OpenGL on this PC")

    def _sync_chips(self):
        for btn, value in ((self._btn_2d, "2d"), (self._btn_3d, "3d")):
            btn.blockSignals(True)
            btn.setChecked(self._mode == value)
            btn.blockSignals(False)

    def _position_chips(self):
        self._chip_bar.adjustSize()
        self._chip_bar.move(max(0, self.width()
                                - self._chip_bar.width() - 10), 10)
        self._chip_bar.raise_()
        # P4: the legend floats bottom-left, wrapped to the
        # container width, clear of the canvas edge.
        legend = getattr(self, "_legend", None)
        if legend is not None:
            legend.setFixedWidth(max(200, self.width() - 20))
            legend.adjustSize()
            legend.move(10, max(0, self.height()
                                - legend.height() - 10))
            legend.raise_()

    def _apply_chip_bar_style(self, bg: str) -> None:
        """The one place the chip bar's sheet lives (ledger)."""
        try:
            self._chip_bar.setStyleSheet(
                f"#galaxyDimBar {{ background: {with_alpha(bg, 175)};"
                f" border-radius: {RADIUS_BTN}px; }}")
        except Exception:  # noqa: BLE001 - theme never breaks the graph
            pass

    def set_theme(self, resolved: dict) -> None:
        """Recolour the galaxy from a resolved theme (P4, D-LIGHT).
        The 2D canvas, the 3D view (when built), the chip bar and
        the legend all follow the same dict. Called by the window's
        appearance pass where it exists; the lazy showEvent lookup
        below covers the pages that build the galaxy before the
        first appearance pass."""
        try:
            self._theme = dict(resolved or {})
        except Exception:  # noqa: BLE001 - theme never breaks the graph
            self._theme = None
        if self._theme is None:
            return
        try:
            self._canvas.set_theme(self._theme)
        except Exception:  # noqa: BLE001
            pass
        view3d = getattr(self, "_view3d", None)
        if view3d is not None:
            setter = getattr(view3d, "set_theme", None)
            if setter is not None:
                try:
                    setter(self._theme)
                except Exception:  # noqa: BLE001
                    pass
        try:
            self._apply_chip_bar_style(self._theme.get("bg", BG))
        except Exception:  # noqa: BLE001
            pass
        legend = getattr(self, "_legend", None)
        if legend is not None:
            try:
                legend.set_theme(self._theme)
            except Exception:  # noqa: BLE001
                pass

    def showEvent(self, event):  # noqa: N802 (Qt naming)
        super().showEvent(event)
        # P4: the Skills page builds the galaxy lazily and never
        # passes its resolved theme down — walk up for the window's
        # _resolved_theme once, so the canvases are themed from the
        # first show instead of painting house-dark on Light.
        if getattr(self, "_theme", None) is None:
            window = self.window()
            resolved = getattr(window, "_resolved_theme", None)
            if isinstance(resolved, dict):
                try:
                    self.set_theme(resolved)
                except Exception:  # noqa: BLE001
                    pass
        if self._mode_pending == "3d":
            self._mode_pending = None
            self._set_mode("3d", persist=False)
        self._position_chips()

    def resizeEvent(self, event):  # noqa: N802 (Qt naming)
        super().resizeEvent(event)
        self._position_chips()

    def _ensure_3d(self) -> bool:
        if self._view3d is not None:
            return True
        if not _GL_AVAILABLE:
            self._gl_unavailable = True
            return False
        try:
            widget = Galaxy3DWidget(self)
        except Exception:  # noqa: BLE001
            self._gl_unavailable = True
            return False
        widget.skill_chosen.connect(self.skill_chosen.emit)
        widget.selection_cleared.connect(self.selection_cleared.emit)
        widget.gl_failed.connect(self._on_gl_failed)
        self._view3d = widget
        self._stack.addWidget(widget)
        widget.set_data(self._galaxy)
        if self._search_text:
            widget.set_search_highlight(self._search_text)
        widget.set_font_scale(getattr(self, "_font_scale", 1.0))
        # P4: a lazily built 3D view takes the stored theme now —
        # otherwise it paints its dark default until the next
        # appearance pass.
        theme = getattr(self, "_theme", None)
        if theme is not None:
            setter = getattr(widget, "set_theme", None)
            if setter is not None:
                try:
                    setter(theme)
                except Exception:  # noqa: BLE001
                    pass
        return True

    def _on_gl_failed(self, error: str = "") -> None:
        """Late GL failure (after the 450 ms ``_verify_gl`` check):
        fall back to 2D. Deferred via singleShot so the mode swap
        never runs re-entrantly inside the failing paintGL."""
        QTimer.singleShot(0, self._fallback_to_2d)

    def _fallback_to_2d(self) -> None:
        if self._mode != "3d":
            return
        self._gl_unavailable = True
        self._disable_3d_chip()
        self._set_mode("2d", persist=True)

    def _set_mode(self, mode: str, persist: bool = True):
        if mode == self._mode:
            # Re-clicking the live chip is a no-op — syncing here
            # would read state back from the hidden renderer and
            # clobber whatever the user just did on stage.
            self._sync_chips()
            return
        if mode == "3d":
            if self._gl_unavailable or not self._ensure_3d():
                self._disable_3d_chip()
                mode = "2d"
        if mode == "3d" and self._view3d is not None:
            view = self._view3d
            if self._search_text:
                view.set_search_highlight(self._search_text)
            selected = self._canvas.selected_name()
            self._stack.setCurrentWidget(view)
            self._mode = "3d"
            view.set_active(True)
            if selected:
                view.select(selected)
            else:
                view.clear_selection()
            # v5.57.1 (item 9): recover an already-stranded
            # camera on re-entry (a stranded camera persists
            # across page switches otherwise). Deliberate
            # framing is untouched — only a stranded one resets.
            if view.is_framing_stranded():
                view.reset_camera()
            view.update()
            QTimer.singleShot(450, self._verify_gl)
        else:
            if self._view3d is not None:
                view = self._view3d
                selected = view.selected_name()
                view.set_active(False)
                self._stack.setCurrentWidget(self._canvas)
                self._mode = "2d"
                if selected:
                    self._canvas.select(selected)
                else:
                    self._canvas.clear_selection()
            else:
                self._stack.setCurrentWidget(self._canvas)
                self._mode = "2d"
        if persist:
            qsettings_set("skills/dimension", self._mode)
        self._sync_chips()
        self._position_chips()

    def _verify_gl(self):
        """First-show safety net: the 3D widget constructed fine
        but its GL context may still be unusable (VMs, remote
        desktop, ancient drivers). If so, fall back to 2D. P4
        (D-GALAXY-3D): the same fallback fires when the 3D
        surface cannot be themed — a 3D view without set_theme
        would ship a dark rectangle in a Light page, so it drops
        to its 2D canvas instead."""
        if self._mode != "3d" or self._view3d is None:
            return
        view = self._view3d
        context = None
        try:
            context = view.context()
        except Exception:  # noqa: BLE001
            context = None
        ok = bool(view.gl_ready) and context is not None \
            and context.isValid() \
            and hasattr(view, "set_theme")
        if not ok:
            self._gl_unavailable = True
            self._disable_3d_chip()
            self._set_mode("2d", persist=True)

    # ------------------------------------------------------------ active

    def _active(self):
        if self._mode == "3d" and self._view3d is not None:
            return self._view3d
        return self._canvas

    @property
    def canvas2d(self) -> Galaxy2DCanvas:
        return self._canvas

    @property
    def view3d(self):
        return self._view3d

    @property
    def galaxy(self) -> GalaxyData:
        return self._galaxy

    # ------------------------------------------------------------ data

    def set_font_scale(self, scale: float) -> None:
        """Scale the painted labels on both renderers (batch 5).

        The 2D canvas always exists; the 3D view is built lazily
        on first use, so it takes the scale when it appears (and
        here when it already exists). The window drives this from
        _apply_appearance; the lazy 3D build re-applies the
        current scale through the same hook.
        """
        try:
            self._font_scale = float(scale)
        except (TypeError, ValueError):
            self._font_scale = 1.0
        self._canvas.set_font_scale(scale)
        view3d = getattr(self, "_view3d", None)
        if view3d is not None:
            setter = getattr(view3d, "set_font_scale", None)
            if setter is not None:
                setter(scale)

    def set_data(self, declarations: list, friendly_names: dict):
        """(Re)build the galaxy from tool declarations + the
        window's friendly-name map. GAPS-29 (E-V1): plugin tools
        are INCLUDED — they land in "More skills" through the
        group_for_name fallback, exactly like the list view.
        (The old docstring said plugins must already be excluded
        by the caller; that exclusion was the E-V1 flaw.)"""
        self._galaxy = build_galaxy(declarations, friendly_names)
        self._canvas.set_data(self._galaxy)
        if self._view3d is not None:
            self._view3d.set_data(self._galaxy)
            if self._search_text:
                self._view3d.set_search_highlight(self._search_text)

    def set_search_highlight(self, text: str):
        self._search_text = (text or "").strip()
        self._canvas.set_search_highlight(text)
        if self._view3d is not None:
            self._view3d.set_search_highlight(text)

    # ------------------------------------------------------------ selection

    def selected_name(self) -> str | None:
        return self._active().selected_name()

    def select(self, name: str | None):
        """Select a star by tool name on the live renderer (and
        keep the hidden one honest for the next swap)."""
        self._active().select(name)
        other = self._canvas if self._active() is self._view3d \
            else self._view3d
        if other is not None:
            # Silent sync through the public API: the live
            # renderer already spoke, so block the hidden one's
            # signals while its selection (and pulse timer) catch
            # up — no re-emit, no stale private-field write.
            other.blockSignals(True)
            try:
                other.select(name)
            finally:
                other.blockSignals(False)

    def clear_selection(self):
        self.select(None)

    def search_dimmed_ids(self) -> set:
        return self._active().search_dimmed_ids()

    def search_matched_ids(self) -> set:
        return self._active().search_matched_ids()

    # ------------------------------------------------------------ event relay

    # Real pointer events land on whichever child covers the
    # widget; these handlers exist so events addressed to the
    # container itself (programmatic senders, and any chrome
    # around the renderers) still reach the active renderer
    # unchanged. The renderers fill the container exactly, so
    # coordinates pass through untouched.
    def _relay(self, event) -> bool:
        from PySide6.QtWidgets import QApplication

        target = self._active()
        if target is None or target is self:
            return False
        etype = event.type()
        # The in-flight event object cannot be re-sent from inside
        # its own delivery — forward a faithful clone.
        if etype in (QEvent.Type.MouseButtonPress,
                     QEvent.Type.MouseButtonRelease,
                     QEvent.Type.MouseButtonDblClick,
                     QEvent.Type.MouseMove):
            clone = QMouseEvent(etype, event.position(),
                                event.globalPosition(), event.button(),
                                event.buttons(), event.modifiers())
            QApplication.sendEvent(target, clone)
        elif etype == QEvent.Type.Wheel:
            clone = QWheelEvent(event.position(),
                                event.globalPosition(),
                                event.pixelDelta(), event.angleDelta(),
                                event.buttons(), event.modifiers(),
                                event.phase(), event.inverted(),
                                event.source())
            QApplication.sendEvent(target, clone)
        else:
            return False
        event.accept()
        return True

    def mousePressEvent(self, event):  # noqa: N802
        if not self._relay(event):
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if not self._relay(event):
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if not self._relay(event):
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        if not self._relay(event):
            super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):  # noqa: N802
        if not self._relay(event):
            super().wheelEvent(event)


# ---------------------------------------------------------------------------
# The detail card (E22): what the chosen star is, and a way to
# start a conversation with it.
# ---------------------------------------------------------------------------

class SkillDetailCard(Card):
    """Shows one skill from the ONE shared detail builder
    (gui/skill_detail.build_skill_detail): friendly title, group,
    outcome description, example request, requirements
    (permission scope), connection state where one applies, the
    raw tool name — plus Pin to Home and "Ask with this".

    Starts (and clear() returns it to) a quiet hint state; the
    window fills it from skill_chosen. The pin state is the same
    store the Centre's Pinned section and the Home dock read,
    and pin_changed tells the page to refresh both.

    P4 (§5): the card IS the one Card now (level 1 surface) —
    the title rides the Card sheet's #cardTitle selector and
    the description its #cardBody selector, so the card needs
    no stylesheet of its own. The group is a real Chip pill in
    the group colour.

    UI Phase 2 fix: the Ask button used to be created inside
    set_font_scale — which referenced the __init__-local
    ``layout`` and raised NameError on every call — so
    _ask_btn never existed, set_skill and clear() raised
    AttributeError, and picking a star showed nothing but the
    hint. The card is built whole in __init__ now; set_font_scale
    only re-applies the raw-name font.
    """

    ask_requested = Signal(str, str)     # name, friendly
    pin_changed = Signal(str, bool)      # name, pinned

    def __init__(self, parent=None, settings=None):
        super().__init__(parent)
        self._settings = settings
        self._private_mode = False
        layout = self.content_layout()
        layout.setSpacing(4)
        self._name = ""
        self._friendly = ""
        self._hint = QLabel("Pick a star to see what it does")
        self._hint.setObjectName("muted")
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setWordWrap(True)
        layout.addWidget(self._hint)
        self._title = QLabel("")
        self._title.setObjectName("cardTitle")
        self._title.setWordWrap(True)
        # P4 (§5): the title is a real 16px section heading, not
        # another 13px muted label — it rides the Card sheet's
        # #cardTitle selector; the size rides QFont here.
        font = QFont()
        font.setPointSizeF(TYPE_SECTION)
        font.setWeight(QFont.Weight.DemiBold)
        self._title.setFont(font)
        layout.addWidget(self._title)
        # P4 (§5): the group is a real pill in the group colour
        # (the Galaxy's semantic palette), not a muted label.
        # Chip is a QLabel, so set_skill's setText/setVisible
        # calls keep working unchanged.
        self._group = Chip("", parent=self)
        group_row = QHBoxLayout()
        group_row.setContentsMargins(0, 0, 0, 0)
        group_row.addWidget(self._group)
        group_row.addStretch(1)
        layout.addLayout(group_row)
        self._description = QLabel("")
        self._description.setObjectName("cardBody")
        self._description.setWordWrap(True)
        font = self._description.font()
        font.setPointSizeF(TYPE_BODY)
        self._description.setFont(font)
        layout.addWidget(self._description)
        self._example = QLabel("")
        self._example.setObjectName("muted")
        self._example.setWordWrap(True)
        layout.addWidget(self._example)
        self._requirements = QLabel("")
        self._requirements.setObjectName("muted")
        self._requirements.setWordWrap(True)
        layout.addWidget(self._requirements)
        self._connection = QLabel("")
        self._connection.setObjectName("muted")
        self._connection.setWordWrap(True)
        layout.addWidget(self._connection)
        self._raw_name = QLabel("")
        self._raw_name.setObjectName("muted")
        # B-R1-7: the raw skill name renders in the mono stack
        # (Share Tech Mono first); the Monospace style hint stays
        # as the fallback when the bundle is absent.
        # Stage 0 features batch 5 (larger text): the explicit
        # QFont overrides the QSS size, so it does not scale with
        # the sheet — set_font_scale re-applies it at the scaled
        # size (the window drives it from _apply_appearance).
        self._font_scale = 1.0
        self._apply_raw_name_font()
        layout.addWidget(self._raw_name)
        layout.addSpacing(6)
        self._pin_btn = QPushButton("Pin to Home")
        self._pin_btn.setObjectName("chipBtn")
        self._pin_btn.clicked.connect(self._toggle_pin)
        layout.addWidget(self._pin_btn)
        self._ask_btn = QPushButton("Ask with this")
        self._ask_btn.setObjectName("primaryBtn")
        self._ask_btn.clicked.connect(self._emit_ask)
        layout.addWidget(self._ask_btn)
        layout.addStretch()
        self.clear()

    def _apply_raw_name_font(self) -> None:
        mono = QFont(first_font_family(MONO_FONT_STACK))
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPixelSize(max(1, round(11 * self._font_scale)))
        self._raw_name.setFont(mono)

    def set_font_scale(self, scale: float) -> None:
        """Scale the raw-name mono label (batch 5, item 12)."""
        try:
            self._font_scale = float(scale)
        except (TypeError, ValueError):
            self._font_scale = 1.0
        self._apply_raw_name_font()

    def _emit_ask(self):
        if self._name:
            self.ask_requested.emit(self._name, self._friendly)

    def _toggle_pin(self):
        if not self._name:
            return
        from .skill_pins import is_pinned, set_pinned

        pinned = not is_pinned(self._name, settings=self._settings)
        set_pinned(self._name, pinned, settings=self._settings)
        self._sync_pin_button()
        self.pin_changed.emit(self._name, pinned)

    def _sync_pin_button(self):
        from .skill_pins import is_pinned

        try:
            pinned = is_pinned(self._name, settings=self._settings)
        except Exception:  # noqa: BLE001 — a failed read
            pinned = False  # shows "Pin to Home", never a lie.
        self._pin_btn.setText(
            "Unpin from Home" if pinned else "Pin to Home")

    def set_private_mode(self, private: bool) -> None:
        """Private mode hides the Pin button (pinning would write
        the pin store — user data — and the drawer suppresses the
        same action)."""
        self._private_mode = bool(private)
        self._pin_btn.setVisible(
            bool(self._name) and not self._private_mode)

    def set_skill(self, name: str, friendly: str, group: str,
                  description: str):
        from .skill_detail import build_skill_detail

        self._name = name or ""
        self._friendly = friendly or name or ""
        # The content comes from the ONE shared detail builder;
        # the passed args are only the fallback when the builder
        # cannot find the tool (a stale star name).
        detail = None
        try:
            detail = build_skill_detail(
                self._name, settings=self._settings)
            # A partial dict must fall back like a missing one:
            # read the fields inside the try, not after it.
            self._friendly = detail["friendly"]
            group = detail["group"]
            description = detail["description"]
        except Exception:  # noqa: BLE001 — the fallback below
            detail = None  # renders the passed args.
        self._hint.setVisible(False)
        self._title.setText(self._friendly)
        self._title.setVisible(True)
        self._group.setText(group or "")
        try:
            self._group.set_chip_color(group_color(group or ""))
        except Exception:  # noqa: BLE001 - the pill keeps its colour
            pass
        self._group.setVisible(bool(group))
        self._description.setText(description or "")
        self._description.setVisible(bool(description))
        if detail is not None:
            self._example.setText(detail["example"] or "")
            self._example.setVisible(bool(detail["example"]))
            self._requirements.setText(detail["requirements"] or "")
            self._requirements.setVisible(bool(detail["requirements"]))
            connection = detail["connection"]
            if connection == "connected":
                conn_text = "Connected — Google account linked"
            elif connection == "not_connected":
                conn_text = ("Not connected — link Google in "
                             "Settings → Your world")
            elif connection == "unknown":
                conn_text = "Couldn't check the connection just now"
            else:
                conn_text = ""
            self._connection.setText(conn_text)
            self._connection.setVisible(bool(conn_text))
        else:
            for widget in (self._example, self._requirements,
                           self._connection):
                widget.setVisible(False)
        # Always sync the pin button, even when detail is None:
        # otherwise it keeps the previous skill's text.
        self._sync_pin_button()
        self._raw_name.setText(self._name)
        self._raw_name.setVisible(bool(self._name))
        self._pin_btn.setVisible(not self._private_mode)
        self._ask_btn.setVisible(True)

    def clear(self):
        self._name = ""
        self._friendly = ""
        self._hint.setVisible(True)
        for widget in (self._title, self._group, self._description,
                       self._example, self._requirements,
                       self._connection, self._raw_name,
                       self._pin_btn, self._ask_btn):
            widget.setVisible(False)

    @property
    def current_name(self) -> str:
        return self._name

    @property
    def current_friendly(self) -> str:
        return self._friendly
