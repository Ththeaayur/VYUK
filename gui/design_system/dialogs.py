"""HudDialog — the one dialog for confirmations, notices and forms
(guide §8, §9.4, §10 Phase C).

It replaces every stock dialog in the product. Behaviour and wording
at each migrated call site stay exactly as they were; only the chrome
changes (chamfered role-line frame, corner ticks, solid surface).
The dialog applies its own token stylesheet, so it also works before
the main window exists (the already-running notice is shown from
main() with no parent and no window sheet).

Button contract (the deny-default rule, unchanged from the stock
dialogs it replaces): confirm() shows Yes / No with No holding
initial focus and the default, unless default=True is passed
explicitly. A dialog failure is the caller's No, exactly as before.
"""

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ..style import (
    ACCENT,
    AMBER,
    BG,
    DANGER,
    DISPLAY_FONT_STACK,
    first_font_family,
    LINE_STRONG,
    MONO_FONT_STACK,
    PRIMARY_WASH,
    SURFACE_L2,
    SURFACE_L1,
    SURFACE_L2,
    TEXT,
    TEXT_DISABLED,
    TEXT_MUTED,
)
from ..style_tokens import RADIUS_MD, RADIUS_SM, TYPE_TITLE
from .palette import qcolor
from .motion import CHAMFER_PX, TICK_PX
from .panels import chamfered_path

_SEVERITY_EDGE = {
    "info": LINE_STRONG,
    "warning": AMBER,
    "danger": DANGER,
}


class HudDialog(QDialog):
    """A Command Deck dialog: chamfered frame, role-line edge, ticks.

    Construct it directly for custom content (use content_layout()),
    or use the information / warning / critical / confirm / details
    classmethods for the standard shapes.
    """

    def __init__(self, parent=None, title="", eyebrow=None,
                 severity="info", destructive=False):
        super().__init__(parent)
        self.setModal(True)
        self.setMinimumWidth(self._minimum_width())
        if title:
            self.setWindowTitle(title)
        self._severity = severity
        self._destructive = destructive
        self._layout = None
        self._buttons = {}
        self._default_button = None
        self._eyebrow = eyebrow
        self._theme = None
        self._apply_theme_sheet(None)
        parent_theme = getattr(parent, "_resolved_theme", None)
        if isinstance(parent_theme, dict):
            self.set_theme(parent_theme)
        # P8 (A13): the countdown row, attached by
        # attach_countdown() on timed dialogs. None until then.
        self._countdown_label = None
        self._countdown_bar = None
        self._countdown_timer = None
        self._countdown_remaining_s = None
        self._initial_focus = None
        self._return_focus = None
        self._focus_captured = False
        self._countdown_announced = False
        self.finished.connect(self._restore_focus)

    def set_initial_focus(self, widget) -> None:
        self._initial_focus = widget

    def _restore_focus(self, *_args) -> None:
        target = self._return_focus
        self._return_focus = None
        if target is None:
            return
        try:
            if target.isVisible() and target.isEnabled():
                window = target.window()
                if window is not None:
                    window.activateWindow()
                target.setFocus(Qt.FocusReason.TabFocusReason)
        except Exception:
            pass

    def set_theme(self, resolved: dict) -> None:
        try:
            self._theme = dict(resolved or {})
        except Exception:
            self._theme = None
        self._apply_theme_sheet(self._theme)
        self.update()

    def _apply_theme_sheet(self, resolved) -> None:
        from .palette import darken, ink_on, luminance, with_alpha

        theme = resolved if isinstance(resolved, dict) else {}
        bg = theme.get("surface_l2") or theme.get("surface_2") or SURFACE_L2
        surface = theme.get("surface_1") or SURFACE_L1
        text = theme.get("text") or TEXT
        muted = theme.get("text_muted") or TEXT_MUTED
        accent = theme.get("accent") or ACCENT
        base_bg = theme.get("bg") or BG
        light = luminance(base_bg) > 0.5
        line = with_alpha(text, 102) if theme else LINE_STRONG
        pressed = theme.get("input_bg") or PRIMARY_WASH
        disabled = theme.get("text_disabled") or TEXT_DISABLED
        danger = darken(DANGER, 0.45) if light else DANGER
        amber = darken(AMBER, 0.55) if light else AMBER
        input_bg = theme.get("input_bg") or SURFACE_L2
        self.setStyleSheet(
            "QDialog { background-color: %s; }"
            "QDialog QLabel { color: %s; }"
            "QDialog QLabel#muted { color: %s; }"
            # §4.6: the primary action is FILLED accent, not a link
            # with a border. Secondary stays L1 + hairline.
            "QDialog QPushButton { background-color: %s;"
            " border: 1px solid %s; border-radius: %spx;"
            " padding: 8px 16px; color: %s; }"
            "QDialog QPushButton:hover { background-color: %s; }"
            "QDialog QPushButton:pressed { background-color: %s; }"
            "QDialog QPushButton:disabled { color: %s; }"
            "QDialog QPushButton#hudDefaultBtn { background-color: %s;"
            " border: 1px solid %s; color: %s; }"
            "QDialog QPushButton#hudDangerBtn { border: 1px solid %s;"
            " color: %s; }"
            # A button that is both default AND danger keeps both
            # stylings (one objectName cannot hold two names, so
            # the danger half rides on a dynamic property).
            "QDialog QPushButton#hudDefaultBtn[danger=\"true\"]"
            " { border: 1px solid %s; color: %s; }"
            "QDialog QPushButton#chipBtn { padding: 8px 14px;"
            " font-size: 12px; }"
            "QDialog QLabel#hudCountdown { color: %s; font-weight: 600; }"
            "QDialog QProgressBar#hudCountdownBar { background-color: %s;"
            " border: 1px solid %s; border-radius: 3px; height: 6px;"
            " text-align: center; }"
            "QDialog QProgressBar#hudCountdownBar::chunk {"
            " background-color: %s; border-radius: 3px; }"
            "QDialog QLineEdit { background-color: %s; color: %s;"
            " border: 1px solid %s; border-radius: %spx;"
            " padding: 8px 12px; }"
            # Phase G: text edits are document surfaces too — a
            # QTextEdit (TermsWidget) fell through to the default
            # light palette inside an otherwise dark dialog.
            # Same treatment as DIALOG_STYLE's QPlainTextEdit rule.
            "QDialog QTextEdit { background-color: %s; color: %s;"
            " border: 1px solid %s; border-radius: %spx; }"
            # P4 (ledger): the title eyebrow rides this sheet too
            # (object name, below) instead of its own call.
            "QDialog QLabel#hudEyebrow { color: %s; }"
            % (
                bg, text, muted, surface, line,
                RADIUS_SM, text, bg, pressed, disabled,
                accent, accent,
                ink_on(accent, BG, theme.get("text") or TEXT),
                danger, danger,
                danger, danger,
                amber, surface, line, amber,
                input_bg, text, line, RADIUS_MD,
                input_bg, text, line, RADIUS_MD,
                muted,
            )
        )

    def _minimum_width(self) -> int:
        """Minimum width, derived from the parent (or screen)
        instead of a hardcoded 480 px that can overflow a narrow
        window: 480 when space allows, 90% of the available width
        otherwise, never below 280."""
        reference = 0
        parent = self.parentWidget()
        if parent is not None:
            reference = parent.width()
        if reference <= 0:
            try:
                screen = QApplication.primaryScreen()
            except Exception:  # noqa: BLE001
                screen = None
            if screen is not None:
                reference = screen.availableGeometry().width()
        if reference <= 0:
            return 480
        return max(280, min(480, int(reference * 0.9)))

    def showEvent(self, event):  # noqa: N802 (Qt naming)
        super().showEvent(event)
        if not self._focus_captured:
            self._focus_captured = True
            try:
                current = QApplication.focusWidget()
                if current is not None and not self.isAncestorOf(current):
                    self._return_focus = current
            except Exception:
                self._return_focus = None
        target = self._initial_focus or self._default_button
        if target is not None:
            try:
                target.setFocus(Qt.FocusReason.TabFocusReason)
            except Exception:
                pass

    # ------------------------------------------------------------ content
    def content_layout(self):
        """The layout custom content goes in (created on first use)."""
        if self._layout is None:
            self._layout = QVBoxLayout(self)
            # §4.6: dialog interior 24px top / 24px sides / 16px
            # bottom (the §3.4 grid).
            self._layout.setContentsMargins(24, 24, 24, 16)
            self._layout.setSpacing(12)
        return self._layout

    def add_title(self, text, eyebrow=None):
        """Title label (20px Orbitron 600 — dialogs are hero
        surfaces, §4.6) with an optional eyebrow above."""
        if eyebrow is not None:
            micro = QLabel(eyebrow)
            micro.setObjectName("hudEyebrow")
            font = QFont(first_font_family(DISPLAY_FONT_STACK), 11)
            font.setLetterSpacing(QFont.PercentageSpacing, 120)
            micro.setFont(font)
            self.content_layout().addWidget(micro)
        title = QLabel(text)
        font = QFont(first_font_family(DISPLAY_FONT_STACK))
        font.setPointSizeF(TYPE_TITLE)
        font.setWeight(QFont.Weight.DemiBold)
        title.setFont(font)
        title.setWordWrap(True)
        self.content_layout().addWidget(title)
        return title

    def add_body(self, text):
        """A word-wrapped body label."""
        body = QLabel(text)
        body.setWordWrap(True)
        self.content_layout().addWidget(body)
        return body

    def add_details(self, details_text):
        """A collapsed details section with a Details toggle button.

        Mirrors the stock detailed-text box: the details start hidden
        and the toggle reveals them. Returns (toggle, label).
        """
        label = QLabel(details_text)
        label.setAccessibleName("Details text")
        label.setWordWrap(True)
        label.setFont(QFont(first_font_family(MONO_FONT_STACK), 11))
        label.setVisible(False)
        toggle = QPushButton("Details")
        toggle.setObjectName("chipBtn")
        toggle.setAccessibleName("Details")
        toggle.setCheckable(True)
        toggle.toggled.connect(label.setVisible)

        def _announce_details(shown):
            from ..accessibility import announce

            announce("Details shown" if shown else "Details hidden",
                     widget=self)

        toggle.toggled.connect(_announce_details)
        self.content_layout().addWidget(toggle)
        self.content_layout().addWidget(label)
        return toggle, label

    def add_buttons(self, specs):
        """Add a button row.

        ``specs`` is a list of (key, label, role, is_default, danger)
        with role "accept" or "reject". The default button holds
        initial focus. Returns {key: button}.
        """
        row = QHBoxLayout()
        row.addStretch(1)
        for key, label, role, is_default, danger in specs:
            button = QPushButton(label)
            if is_default:
                button.setObjectName("hudDefaultBtn")
                button.setDefault(True)
                # Focus moves to showEvent — focusing during
                # construction fires before the dialog is visible.
                self._default_button = button
            if danger:
                if is_default:
                    # One objectName cannot hold both names: keep
                    # the default name and carry danger as a
                    # dynamic property (see the stylesheet rule).
                    button.setProperty("danger", True)
                else:
                    button.setObjectName("hudDangerBtn")
            if role == "accept":
                button.clicked.connect(self.accept)
            else:
                button.clicked.connect(self.reject)
            row.addWidget(button)
            self._buttons[key] = button
        self.content_layout().addLayout(row)
        ordered = [self._buttons[key] for key, *_rest in specs
                   if key in self._buttons]
        for first, second in zip(ordered, ordered[1:]):
            QWidget.setTabOrder(first, second)
        return self._buttons

    def button(self, key):
        """The button built for ``key`` (or None)."""
        return self._buttons.get(key)

    # ------------------------------------------------------------ countdown
    def attach_countdown(self, timeout_s, consequence, on_expire=None):
        """Show a visible countdown on a timed dialog (P8, §7 A13).

        Adds a countdown label ("58s left — …") plus a draining
        bar to the dialog, ticking every 250 ms. ``consequence``
        is the plain-language outcome of expiry ("If you don't
        answer in 60s, this is denied and listed under Missed
        approvals…") — it is shown from the first paint, never
        discovered after the fact. On expiry the timer stops
        and ``on_expire`` runs (default: reject the dialog).
        Returns the QTimer so the caller can stop it in its
        teardown; the dialog also exposes ``_countdown_label``,
        ``_countdown_bar`` and ``_countdown_remaining_s`` for
        tests. A second call replaces the first timer.
        """
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QLabel, QProgressBar

        try:
            total_ms = max(1, int(float(timeout_s) * 1000))
        except (TypeError, ValueError):
            total_ms = 60000
        if self._countdown_timer is not None:
            try:
                self._countdown_timer.stop()
            except Exception:  # noqa: BLE001 — teardown never raises
                pass
        label = QLabel()
        label.setObjectName("hudCountdown")
        label.setWordWrap(True)
        bar = QProgressBar()
        bar.setAccessibleName("Time left to answer")
        bar.setAccessibleDescription(str(consequence or ""))
        bar.setObjectName("hudCountdownBar")
        bar.setRange(0, total_ms)
        bar.setValue(total_ms)
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        layout = self.content_layout()
        layout.addWidget(label)
        layout.addWidget(bar)
        state = {"remaining_ms": total_ms, "shown_s": -1}

        def _render():
            remaining = max(0, state["remaining_ms"])
            secs = (remaining + 999) // 1000
            if secs != state["shown_s"]:
                state["shown_s"] = secs
                label.setText(f"{secs}s left — {consequence}")
                if 0 < secs <= 10 and not self._countdown_announced:
                    self._countdown_announced = True
                    from ..accessibility import announce

                    announce(
                        f"{secs} seconds left. {consequence}",
                        assertive=True, widget=self)
            bar.setValue(remaining)
            self._countdown_remaining_s = secs

        def _tick():
            state["remaining_ms"] -= 250
            _render()
            if state["remaining_ms"] <= 0:
                try:
                    timer.stop()
                except Exception:  # noqa: BLE001 — teardown
                    pass
                if on_expire is not None:
                    on_expire()
                else:
                    self.reject()

        _render()
        timer = QTimer(self)
        timer.setInterval(250)
        timer.timeout.connect(_tick)
        self._countdown_label = label
        self._countdown_bar = bar
        self._countdown_timer = timer
        timer.start()
        return timer

    def stop_countdown(self):
        """Stop the attached countdown timer, if any."""
        if self._countdown_timer is not None:
            try:
                self._countdown_timer.stop()
            except Exception:  # noqa: BLE001 — teardown never raises
                pass

    # ------------------------------------------------------------ chrome
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        from .palette import darken, luminance, with_alpha

        theme = self._theme if isinstance(self._theme, dict) else {}
        light = luminance(theme.get("bg") or BG) > 0.5
        danger = darken(DANGER, 0.45) if light else DANGER
        amber = darken(AMBER, 0.55) if light else AMBER
        edge = danger if self._destructive else {
            "warning": amber,
            "danger": danger,
        }.get(self._severity,
              with_alpha(theme["text"], 102) if theme.get("text")
              else LINE_STRONG)
        painter.setPen(QPen(qcolor(edge), 1))
        painter.drawPath(chamfered_path(rect, CHAMFER_PX))
        painter.setPen(QPen(qcolor(theme.get("accent") or ACCENT), 2))
        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        painter.drawPolyline(
            [QPoint(x, y + TICK_PX), QPoint(x, y), QPoint(x + TICK_PX, y)]
        )
        painter.drawPolyline(
            [
                QPoint(x + w - TICK_PX, y + h),
                QPoint(x + w, y + h),
                QPoint(x + w, y + h - TICK_PX),
            ]
        )
        painter.end()

    # ------------------------------------------------------------ standard shapes
    @classmethod
    def _notice(cls, parent, title, text, severity, eyebrow=None):
        from ..plain_error import plain_display_text

        dialog = cls(parent, title=title, eyebrow=eyebrow, severity=severity)
        dialog.add_title(title, eyebrow=eyebrow)
        dialog.add_body(plain_display_text(text))
        dialog.add_buttons([("ok", "OK", "accept", True, False)])
        dialog.finished.connect(dialog.deleteLater)
        dialog.exec()
        return None

    @classmethod
    def information(cls, parent, title, text, eyebrow=None):
        """A notice box. Returns None (the stock information shape)."""
        return cls._notice(parent, title, text, "info", eyebrow)

    @classmethod
    def warning(cls, parent, title, text, eyebrow=None):
        """A warning box. Returns None (the stock warning shape)."""
        return cls._notice(parent, title, text, "warning", eyebrow)

    @classmethod
    def critical(cls, parent, title, text, eyebrow=None):
        """A critical box. Returns None (the stock critical shape)."""
        return cls._notice(parent, title, text, "danger", eyebrow)

    @classmethod
    def confirm(cls, parent, title, text, default=False, destructive=False,
                eyebrow=None):
        """A Yes / No question. Returns True only on Yes.

        ``default`` names the button holding initial focus and the
        default: False (the product default) means No. A failure to
        show the dialog is the caller's No, as before.
        """
        dialog = cls(parent, title=title, eyebrow=eyebrow,
                     severity="danger" if destructive else "info",
                     destructive=destructive)
        dialog.add_title(title, eyebrow=eyebrow)
        dialog.add_body(text)
        dialog.add_buttons([
            ("yes", "Yes", "accept", bool(default), bool(destructive)),
            ("no", "No", "reject", not bool(default), False),
        ])
        dialog.finished.connect(dialog.deleteLater)
        return dialog.exec() == QDialog.Accepted

    @classmethod
    def details(cls, parent, title, text, details_text, eyebrow=None):
        """A notice box with a collapsed details section."""
        dialog = cls(parent, title=title, eyebrow=eyebrow, severity="info")
        dialog.add_title(title, eyebrow=eyebrow)
        dialog.add_body(text)
        toggle, _label = dialog.add_details(details_text)
        dialog.add_buttons([("ok", "OK", "accept", True, False)])
        QWidget.setTabOrder(toggle, dialog.button("ok"))
        dialog.finished.connect(dialog.deleteLater)
        dialog.exec()
        return None

    @classmethod
    def prompt(cls, parent, title, text, placeholder="", masked=False,
               ok_label="OK", eyebrow=None):
        """One in-theme text input (§4.6) — replaces the stock
        text-input dialog (used twice in a row for passphrase /
        voice PIN). One entry, masked input with a show/hide
        toggle when ``masked``. Returns the entered text, or None
        on cancel / dialog failure (the caller's No)."""
        dialog = cls(parent, title=title, eyebrow=eyebrow, severity="info")
        dialog.add_title(title, eyebrow=eyebrow)
        dialog.add_body(text)
        field = QLineEdit()
        field.setPlaceholderText(placeholder)
        field.setAccessibleName(placeholder or title)
        if masked:
            field.setEchoMode(QLineEdit.EchoMode.Password)
        dialog.content_layout().addWidget(field)
        show = None
        if masked:
            show = QCheckBox("Show")
            show.toggled.connect(
                lambda checked: field.setEchoMode(
                    QLineEdit.EchoMode.Normal if checked
                    else QLineEdit.EchoMode.Password))
            dialog.content_layout().addWidget(show)
        dialog.add_buttons([
            (ok_label, ok_label, "accept", True, False),
            ("cancel", "Cancel", "reject", False, False),
        ])
        chain = [field] + ([show] if show is not None else []) + [
            dialog.button(ok_label), dialog.button("cancel")]
        for first, second in zip(chain, chain[1:]):
            QWidget.setTabOrder(first, second)
        dialog.set_initial_focus(field)
        dialog.finished.connect(dialog.deleteLater)
        if dialog.exec() != QDialog.Accepted:
            return None
        return field.text()

    @classmethod
    def _pick_preamble(cls, parent, title, text, choose_label, eyebrow=None):
        """The in-theme preamble shared by the file pickers
        (§4.6): explains what is being picked and why, and the
        native dialog is never the first thing the user sees
        for the task. Returns True when the user presses the
        Choose button, False on Cancel / dialog failure."""
        dialog = cls(parent, title=title, eyebrow=eyebrow, severity="info")
        dialog.add_title(title, eyebrow=eyebrow)
        dialog.add_body(text)
        dialog.add_buttons([
            ("choose", choose_label, "accept", True, False),
            ("cancel", "Cancel", "reject", False, False),
        ])
        dialog.finished.connect(dialog.deleteLater)
        return dialog.exec() == QDialog.Accepted

    @classmethod
    def pick_file(cls, parent, title, text, file_filter="All files (*)",
                  save=False, eyebrow=None, initial=""):
        """An in-theme file-picker shell (§4.6): the in-theme
        preamble explains what is being picked and why, and the
        result returns to the in-theme flow — the native dialog
        is never the first thing the user sees for the task.
        ``initial`` is the suggested file name / folder the
        native picker opens on ("" = the picker default).
        Returns the chosen path, or "" on cancel / failure."""
        if not cls._pick_preamble(parent, title, text, "Choose file",
                                 eyebrow):
            return ""
        try:
            if save:
                path, _ = QFileDialog.getSaveFileName(
                    parent, title, initial, file_filter)
            else:
                path, _ = QFileDialog.getOpenFileName(
                    parent, title, initial, file_filter)
        except Exception:  # noqa: BLE001 — a failed picker is ""
            return ""
        return path or ""

    @classmethod
    def pick_files(cls, parent, title, text,
                   file_filter="All files (*)", eyebrow=None, initial=""):
        """Multiple-file sibling of pick_file (P9, §4.6): the
        same in-theme preamble, then the native multi-select
        picker. ``initial`` is the folder the native picker
        opens on. Returns the list of chosen paths, or [] on
        cancel / failure."""
        if not cls._pick_preamble(parent, title, text, "Choose files",
                                 eyebrow):
            return []
        try:
            paths, _ = QFileDialog.getOpenFileNames(
                parent, title, initial, file_filter)
        except Exception:  # noqa: BLE001 — a failed picker is []
            return []
        return list(paths or [])

    @classmethod
    def pick_folder(cls, parent, title, text, eyebrow=None, initial=""):
        """Folder sibling of pick_file (P9, §4.6): the same
        in-theme preamble, then the native folder picker.
        ``initial`` is the folder the native picker opens on.
        Returns the chosen folder, or "" on cancel / failure."""
        if not cls._pick_preamble(parent, title, text, "Choose folder",
                                 eyebrow):
            return ""
        try:
            path = QFileDialog.getExistingDirectory(
                parent, title, initial)
        except Exception:  # noqa: BLE001 — a failed picker is ""
            return ""
        return path or ""

    @classmethod
    def prompt_confirm(cls, parent, title, text, confirm_text,
                       placeholder="", masked=True, ok_label="Save",
                       eyebrow=None, validate=None):
        """One in-theme secure input with confirmation (P8, §4.6).

        Replaces the stock text-input dialog, asked twice in a
        row (passphrase / voice PIN): ONE dialog, TWO fields —
        the value and "type it again" — with a show/hide toggle
        when ``masked``. A mismatch (or an empty value, or a
        ``validate`` failure) shows a §4.5 error in place
        (icon + headline + fix action) and the dialog stays
        open; nothing is stored until the two fields agree.
        ``validate`` takes the value and returns None, a
        plain-words error sentence, or a (headline, sentence)
        pair. Returns the entered text, or None on cancel /
        dialog failure (the caller's No).
        """
        from .error_state import ErrorState

        dialog = cls(parent, title=title, eyebrow=eyebrow, severity="info")
        dialog.add_title(title, eyebrow=eyebrow)
        dialog.add_body(text)
        first = QLineEdit()
        first.setPlaceholderText(placeholder)
        first.setAccessibleName(placeholder or title)
        second = QLineEdit()
        second.setPlaceholderText(confirm_text)
        second.setAccessibleName(confirm_text or title)
        if masked:
            first.setEchoMode(QLineEdit.EchoMode.Password)
            second.setEchoMode(QLineEdit.EchoMode.Password)
        dialog.content_layout().addWidget(first)
        dialog.content_layout().addWidget(second)
        show = None
        if masked:
            show = QCheckBox("Show")
            show.toggled.connect(
                lambda checked: (
                    first.setEchoMode(
                        QLineEdit.EchoMode.Normal if checked
                        else QLineEdit.EchoMode.Password),
                    second.setEchoMode(
                        QLineEdit.EchoMode.Normal if checked
                        else QLineEdit.EchoMode.Password)))
            dialog.content_layout().addWidget(show)
        error = ErrorState(
            headline="They did not match",
            sentence="Type the same value in both boxes.",
            fix_label="Try again", inline=True)
        error.setVisible(False)

        def _fix():
            error.setVisible(False)
            second.clear()
            first.setFocus()
            first.selectAll()

        error.fix_requested.connect(_fix)
        dialog.content_layout().addWidget(error)
        dialog._prompt_confirm_error = error
        dialog._prompt_confirm_first = first
        dialog._prompt_confirm_second = second

        def _show_error(headline, sentence):
            from ..accessibility import announce

            error.set_headline(headline)
            error.set_sentence(sentence)
            error.setVisible(True)
            announce(f"{headline}. {sentence}",
                     assertive=True, widget=dialog)

        def _try_accept():
            value = first.text()
            if not value.strip():
                _show_error(
                    "Nothing entered",
                    "Type a value in both boxes, then try again.")
                return
            if value != second.text():
                _show_error(
                    "They did not match",
                    "Type the same value in both boxes.")
                return
            if validate is not None:
                try:
                    problem = validate(value)
                except Exception:  # noqa: BLE001 — a broken
                    problem = "That value could not be checked."  # check
                if problem:
                    if isinstance(problem, (tuple, list)) \
                            and len(problem) == 2:
                        _show_error(str(problem[0]), str(problem[1]))
                    else:
                        _show_error("Check what you typed", str(problem))
                    return
            dialog.accept()

        row = QHBoxLayout()
        row.addStretch(1)
        btn_ok = QPushButton(ok_label)
        btn_ok.setObjectName("hudDefaultBtn")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(_try_accept)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(dialog.reject)
        row.addWidget(btn_ok)
        row.addWidget(btn_cancel)
        dialog.content_layout().addLayout(row)
        dialog._buttons = {"ok": btn_ok, "cancel": btn_cancel}
        chain = [first, second] + \
            ([show] if show is not None else []) + [btn_ok, btn_cancel]
        for _first, _second in zip(chain, chain[1:]):
            QWidget.setTabOrder(_first, _second)
        dialog.set_initial_focus(first)
        dialog.finished.connect(dialog.deleteLater)
        if dialog.exec() != QDialog.Accepted:
            return None
        return first.text()

    @classmethod
    def pick_color(cls, parent, title, current=ACCENT, eyebrow=None):
        """An in-theme colour picker (P8, §7 A14).

        Replaces the native ``QColorDialog``: a grid of the
        named theme accents (``gui/theme.py`` ACCENT_CHOICES —
        name under each swatch, never nameless) plus a custom
        hex field with a live preview. No native dialog is
        opened anywhere in this path. Returns the chosen hex
        ("#RRGGBB", upper case) or None on cancel / failure.
        An invalid hex shows a §4.5 error in place and the
        dialog stays open.
        """
        from PySide6.QtWidgets import QLineEdit

        from .error_state import ErrorState
        from ..style import ACCENT

        try:
            from ..theme import ACCENT_CHOICES
            swatches = [(str(name), str(accent))
                        for name, accent, _accent2 in ACCENT_CHOICES]
        except Exception:  # noqa: BLE001 — fall back to the
            swatches = [("Cyan", ACCENT)]  # house accent alone
        current = str(current or ACCENT).strip() or ACCENT
        if not current.startswith("#"):
            current = "#" + current
        dialog = cls(parent, title=title, eyebrow=eyebrow, severity="info")
        dialog.add_title(title, eyebrow=eyebrow)
        dialog.add_body(
            "Pick a colour. The swatches are the named theme "
            "accents; or type any hex colour below.")
        state = {"selected": current.upper()}

        preview = QLabel("  ")
        preview.setFixedSize(64, 32)
        preview.setObjectName("hudColorPreview")
        preview_row = QHBoxLayout()
        preview_row.addWidget(preview)
        hex_label = QLabel(state["selected"])
        hex_label.setObjectName("muted")
        preview_row.addWidget(hex_label)
        preview_row.addStretch(1)
        dialog.content_layout().addLayout(preview_row)
        dialog._pick_color_preview = preview
        dialog._pick_color_hex_label = hex_label

        def _paint_preview():
            preview.setStyleSheet(
                "background-color: %s; border: 1px solid %s;"
                " border-radius: 8px;" % (state["selected"], ACCENT))

        _paint_preview()
        buttons = {}

        def _select(hex_value, name):
            state["selected"] = str(hex_value).upper()
            hex_label.setText(state["selected"])
            hex_field.setText(state["selected"])
            _paint_preview()
            for _hex, _btn in buttons.values():
                _btn.setChecked(
                    _hex.upper() == state["selected"])
                _btn.setStyleSheet(
                    "background-color: %s; border: 2px solid %s;"
                    " border-radius: 8px;"
                    % (_hex, ACCENT
                       if _hex.upper() == state["selected"] else _hex))

        # One vertical stack per swatch (button + name under it),
        # laid out in a row — the name is truly under its swatch.
        from PySide6.QtWidgets import QVBoxLayout, QWidget

        cols = QHBoxLayout()
        cols.setSpacing(8)
        for name, hex_value in swatches:
            cell = QWidget()
            cell_layout = QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(4)
            btn = QPushButton("")
            btn.setAccessibleName(f"{name} accent")
            btn.setCheckable(True)
            btn.setChecked(
                str(hex_value).upper() == state["selected"])
            btn.setToolTip(name)
            btn.setFixedSize(46, 30)
            btn.setStyleSheet(
                "background-color: %s; border: 2px solid %s;"
                " border-radius: 8px;" % (hex_value, hex_value))
            btn.clicked.connect(
                lambda _checked=False, _h=hex_value, _n=name:
                _select(_h, _n))
            buttons[name] = (hex_value, btn)
            cell_layout.addWidget(btn)
            name_label = QLabel(name)
            name_label.setObjectName("muted")
            name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cell_layout.addWidget(name_label)
            cols.addWidget(cell)
        cols.addStretch(1)
        dialog.content_layout().addLayout(cols)
        dialog._pick_color_buttons = buttons

        hex_field = QLineEdit()
        hex_field.setPlaceholderText(ACCENT)
        hex_field.setText(state["selected"])
        dialog.content_layout().addWidget(hex_field)
        dialog._pick_color_hex_field = hex_field

        def _on_hex_changed(text):
            text = str(text or "").strip()
            if len(text) == 7 and text.startswith("#"):
                try:
                    int(text[1:], 16)
                except ValueError:
                    return
                state["selected"] = text.upper()
                hex_label.setText(state["selected"])
                _paint_preview()

        hex_field.textChanged.connect(_on_hex_changed)
        error = ErrorState(
            headline="That is not a colour",
            sentence="Use 6 hex digits, like " + ACCENT + ".",
            fix_label="Use the current colour",
            severity="warning", inline=True)
        error.setVisible(False)

        def _fix_hex():
            error.setVisible(False)
            hex_field.setText(state["selected"])
            hex_field.setFocus()

        error.fix_requested.connect(_fix_hex)
        dialog.content_layout().addWidget(error)
        dialog._pick_color_error = error

        def _show_hex_error():
            from ..accessibility import announce

            error.setVisible(True)
            announce(
                "That is not a colour. Use 6 hex digits, like "
                + ACCENT + ".",
                assertive=True, widget=dialog)

        def _try_accept():
            text = hex_field.text().strip()
            if text:
                if len(text) == 7 and text.startswith("#"):
                    try:
                        int(text[1:], 16)
                    except ValueError:
                        _show_hex_error()
                        return
                    state["selected"] = text.upper()
                else:
                    _show_hex_error()
                    return
            dialog.accept()

        row = QHBoxLayout()
        row.addStretch(1)
        btn_ok = QPushButton("Use this colour")
        btn_ok.setObjectName("hudDefaultBtn")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(_try_accept)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(dialog.reject)
        row.addWidget(btn_ok)
        row.addWidget(btn_cancel)
        dialog.content_layout().addLayout(row)
        dialog._buttons = {"ok": btn_ok, "cancel": btn_cancel}
        hex_field.setAccessibleName("Hex colour")
        chain = [btn for _hex, btn in buttons.values()] + \
            [hex_field, btn_ok, btn_cancel]
        for _first, _second in zip(chain, chain[1:]):
            QWidget.setTabOrder(_first, _second)
        dialog.set_initial_focus(hex_field)
        dialog.finished.connect(dialog.deleteLater)
        if dialog.exec() != QDialog.Accepted:
            return None
        return state["selected"]
