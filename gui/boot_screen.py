"""R7-2 — the boot moment (jarvis-mark-i pattern, own code).

Phase 2 (installer wizard): RETIRED as first paint. The first
paint is the splash (gui/window_widgets_splash.py
SplashIgnition) — the orb ignites there, with a visible Skip
button and the boot diagnostics behind a Details affordance.
This overlay is no longer shown at startup (the shell's boot
driver stopped calling it); the class, the "Don't show again"
key (``boot/show_boot``), and show/hide/paint stay intact and
importable — the jarvis-mark-i suite pins them, and the
Settings toggle still reads/writes the key — but nothing in
the product shows the overlay any more. A follow-up should
either remove the Settings toggle or re-point it at the
splash; until then the toggle is vestigial (it stores a
preference nothing consults).

What the overlay was (kept for the record): the first paint
of the app — the orb ignites, the name resolves, a thin
progress bar fills as the boot checks land. Not a terminal
dump — the boot-terminal rows (gui/boot_lines.py) live behind
a "Details" disclosure for support, never as the first thing
a buyer sees.

* ``boot_lines`` (gui/boot_lines.py, pure) turns a boot report
  (the core/desktop/boot_sequence.py ``report()`` dict — beats,
  every stage with its verdict, the log, the greeting) into
  boot-terminal rows. Pure so the lab can prove it on both
  interpreters, the agent_overlay.py two-layer pattern.
* ``BootScreen`` is the Qt overlay: a panel over the window while
  the sequence runs, dismissed on completion or on skip. It never
  blocks the event loop, and it never renders through _on_status
  (a boot status would falsely clear the session-liveness probe).
* Skip is a visible button on first paint (plus the shell's
  Escape shortcut, unchanged): it runs the shell's own skip path
  when one is present — the same method the shortcut calls — so
  the sequence ends cleanly and the report records the skip.
  Without a shell skip path it simply dismisses the overlay.
* "Don't show again" is honoured: the choice persists in
  QSettings (``boot/show_boot``) and show_report() refuses to
  show the overlay again. There is no Settings toggle for it
  yet — a P6 follow-up owns adding one (the key is documented
  here so the toggle has a target).
* VYUK's own words only: no Marvel marks, no "INITIALIZE", no
  arc-reactor imagery. Every colour comes from the caller's
  theme triple or the P1 tokens, never a literal (the
  test_commanddeck_guards colour rule).
"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .boot_lines import boot_lines, boot_progress
from .style import (
    ACCENT,
    BG,
    DISPLAY_FONT_STACK,
    first_font_family,
    GLASS,
    MONO_FONT_STACK,
    RADIUS_BTN,
    TEXT,
    TEXT_MUTED,
    TYPE_DISPLAY,
)
from .visualizer import OrbVisualizer

#: QSettings key for the "Don't show again" choice. True (show)
#: is the default; False hides the boot overlay on every launch.
SHOW_BOOT_KEY = "boot/show_boot"


def boot_enabled() -> bool:
    """True unless the user chose "Don't show again". Never raises."""
    try:
        from voice_assistant.core.gui_facade import (
            qsettings_get as _get)
        return bool(_get(SHOW_BOOT_KEY))
    except Exception:  # noqa: BLE001 — unreadable reads as shown
        return True


def set_boot_enabled(enabled: bool) -> None:
    """Persist the "Don't show again" choice. Never raises."""
    try:
        from voice_assistant.core.gui_facade import (
            qsettings_set as _set)
        _set(SHOW_BOOT_KEY, bool(enabled))
    except Exception:  # noqa: BLE001 — the preference is a nicety
        pass


class BootScreen(QWidget):
    """The boot overlay: the orb-ignition moment.

    A child of the main window, sized to it on every report, shown
    while the boot sequence runs and hidden on completion or skip.
    The overlay itself is transparent for mouse events (clicks
    pass through to the window) — the Skip button, the "Don't
    show again" checkbox and the Details toggle are child widgets,
    and children still receive their clicks. The boot is a ritual,
    never a gate.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._report = None
        self._highlight = None
        self._mid = None
        self._edge = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)
        root.addStretch(1)

        column = QWidget()
        column.setMaximumWidth(460)
        col = QVBoxLayout(column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        self._orb = OrbVisualizer()
        self._orb.setMinimumSize(200, 200)
        self._orb.setMaximumSize(240, 240)
        self._orb.set_state("IDLE")
        col.addWidget(self._orb,
                      alignment=Qt.AlignmentFlag.AlignCenter)

        name = QLabel("VYUK")
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        _name_font = QFont(first_font_family(DISPLAY_FONT_STACK))
        _name_font.setPixelSize(TYPE_DISPLAY)
        _name_font.setWeight(QFont.Weight.DemiBold)
        name.setFont(_name_font)
        name.setStyleSheet(
            f"color: {TEXT}; background: transparent; border: none;")
        col.addWidget(name)

        self._status = QLabel("Starting up…")
        self._status.setObjectName("muted")
        self._status.setWordWrap(True)
        self._status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status.setStyleSheet(
            f"color: {TEXT_MUTED}; background: transparent;"
            " border: none;")
        col.addWidget(self._status)

        self._progress = QProgressBar()
        self._progress.setAccessibleName("Boot progress")
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.setTextVisible(False)
        self._progress.setFixedHeight(6)
        self._progress.setStyleSheet(
            f"QProgressBar {{ background: {GLASS}; border: none;"
            f" border-radius: {RADIUS_BTN}px; }}"
            f"QProgressBar::chunk {{ background: {ACCENT};"
            f" border-radius: {RADIUS_BTN}px; }}")
        col.addWidget(self._progress)

        controls = QHBoxLayout()
        controls.setSpacing(12)
        self._skip_btn = QPushButton("Skip")
        self._skip_btn.setObjectName("chipBtn")
        self._skip_btn.setAccessibleName("Skip the boot screen")
        self._skip_btn.clicked.connect(self._on_skip)
        controls.addWidget(self._skip_btn)
        controls.addStretch(1)
        self._hide_again = QCheckBox("Don't show again")
        self._hide_again.setAccessibleName("Don't show the boot screen again")
        self._hide_again.toggled.connect(self._on_hide_again)
        controls.addWidget(self._hide_again)
        col.addLayout(controls)

        self._details_toggle = QPushButton("Details")
        self._details_toggle.setObjectName("chipBtn")
        self._details_toggle.setCheckable(True)
        self._details_toggle.setAccessibleName("Boot details")
        self._details_toggle.toggled.connect(self._on_details)
        col.addWidget(self._details_toggle,
                      alignment=Qt.AlignmentFlag.AlignLeft)

        self._details = QLabel("")
        self._details.setObjectName("muted")
        self._details.setWordWrap(True)
        self._details.setFont(
            QFont(first_font_family(MONO_FONT_STACK), 11))
        self._details.setStyleSheet(
            f"color: {TEXT_MUTED}; background: transparent;"
            " border: none;")
        self._details.setVisible(False)
        col.addWidget(self._details)

        root.addWidget(column, alignment=Qt.AlignmentFlag.AlignCenter)
        root.addStretch(1)
        self.hide()

    def set_palette(self, highlight, mid, edge):
        """The theme triple the panel paints in (from the orb's
        ``_colors()`` — the same Aura blue the orb already is)."""
        self._highlight = highlight
        self._mid = mid
        self._edge = edge

    def show_report(self, report):
        """Show the overlay with this boot report (a dict from
        ``BootSequence.report()``). Fits the parent window, raises,
        repaints. Refuses to show when the user chose "Don't show
        again". Never raises."""
        try:
            if not boot_enabled():
                return
            self._report = report
            parent = self.parentWidget()
            if parent is not None:
                self.setGeometry(parent.rect())
            self._refresh_from_report()
            self.show()
            self.raise_()
            self.update()
        except Exception:  # noqa: BLE001 — the boot never breaks startup
            pass

    def hide_screen(self):
        """Dismiss the overlay. Never raises."""
        try:
            self.hide()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ internals

    def _refresh_from_report(self):
        """Repaint the progress, status and details from the
        current report. Read-only — showing the overlay never
        writes anything."""
        report = self._report or {}
        checked, total = boot_progress(report)
        if total > 0:
            self._progress.setRange(0, total)
            self._progress.setValue(checked)
        else:
            self._progress.setRange(0, 0)
        greeting = (report.get("greeting") or "").strip()
        self._status.setText(greeting or "Starting up…")
        lines = boot_lines(report)
        self._details.setText("\n".join(text for text, _kind in lines))

    def _on_skip(self):
        """The visible Skip: run the shell's own skip path when
        one is present (the same method the Escape shortcut
        calls — the sequence ends cleanly and the report records
        the skip), otherwise just dismiss the overlay."""
        parent = self.parentWidget()
        skip = getattr(parent, "_skip_boot_sequence", None)
        if callable(skip):
            try:
                skip()
                return
            except Exception:  # noqa: BLE001 — fall through to hide
                pass
        self.hide_screen()

    def _on_hide_again(self, checked: bool):
        """"Don't show again": persist the choice at once and
        dismiss the overlay — the choice is honoured from the
        next launch (and this one: the overlay is gone)."""
        if not checked:
            set_boot_enabled(True)
            return
        set_boot_enabled(False)
        self.hide_screen()

    def _on_details(self, checked: bool):
        self._details.setVisible(bool(checked))
        self._details_toggle.setText(
            "Hide details" if checked else "Details")

    def paintEvent(self, event):  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._edge is not None:
            edge = self._edge
            panel = QColor(max(0, edge.red() // 12),
                           max(0, edge.green() // 12),
                           max(0, edge.blue() // 12), 232)
        else:
            panel = QColor(BG)
            panel.setAlpha(232)
        painter.fillRect(self.rect(), panel)
        painter.end()
