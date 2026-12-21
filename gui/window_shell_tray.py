# Refactor Phase 1 step 5: ShellMixin panel mixin, moved verbatim from gui/window_shell.py.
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
from PySide6.QtCore import (
    QEvent,
    QRectF,
    QSettings,
    QSize,
    QThread,
    Qt,
    QTimer,
    Signal,
)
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
from voice_assistant.core.gui_facade import config
from .icons import make_icon
from voice_assistant.core.gui_facade import qsettings_get


class ShellTrayMixin:

    def _tray_name(self):
        raw = getattr(config, "assistant_name", "")
        if not isinstance(raw, str):
            return "VYUK"
        format_chars = frozenset(
            "\u00ad\u061c\u200b\u200c\u200d\u200e\u200f"
            "\u202a\u202b\u202c\u202d\u202e\u2060\u2066"
            "\u2067\u2068\u2069\ufeff")
        clean = "".join(
            ch for ch in raw
            if ch not in format_chars
            and not 0x7f <= ord(ch) <= 0x9f)
        return " ".join(clean.split())[:60] or "VYUK"

    def _setup_tray(self):
        icon_path = _ASSETS / "vyuk_icon.png"
        if icon_path.exists():
            self._app_icon = QIcon(str(icon_path))
        else:
            self._app_icon = make_icon("spark", ACCENT, 24)
        self.setWindowIcon(self._app_icon)
        self.tray = None
        try:
            if QSystemTrayIcon.isSystemTrayAvailable():
                tray = QSystemTrayIcon(self._app_icon, self)
                tray.setToolTip(self._tray_name())
                menu = QMenu()
                act_open = menu.addAction("Open " + self._tray_name().replace("&", "&&"))
                self.tray_open_action = act_open
                act_open.triggered.connect(self._tray_open)
                # v5.31: quick actions — connect and mute without
                # opening the window. Labels/states sync from
                # _update_tray_state and _toggle_mute.
                self.tray_connect_action = menu.addAction("Connect")
                self.tray_connect_action.triggered.connect(
                    self._toggle_connection)
                self.tray_mute_action = menu.addAction("Mute")
                self.tray_mute_action.setCheckable(True)
                self.tray_mute_action.triggered.connect(
                    self._tray_toggle_mute)
                self.tray_mini_action = menu.addAction("Show mini orb")
                self.tray_mini_action.setCheckable(True)
                self.tray_mini_action.setChecked(
                    qsettings_get("presence/mini_orb", settings=self.settings) is True)
                self.tray_mini_action.triggered.connect(
                    lambda checked=False: self._set_mini_orb_visible(bool(checked)))
                # R8-6 (yasb port): the status strip toggle, beside the
                # mini orb — same shape, but opt-in and off by default.
                self.tray_strip_action = menu.addAction("Show status strip")
                self.tray_strip_action.setCheckable(True)
                self.tray_strip_action.setChecked(
                    qsettings_get("presence/status_strip", settings=self.settings) is True)
                self.tray_strip_action.triggered.connect(
                    lambda checked=False: self._set_status_strip_visible(bool(checked)))
                # Hardening (v4.3): the failsafe watchdog's human
                # re-arm. Disabled while her hands are healthy; the
                # trip slot enables it.
                self.tray_rearm_action = menu.addAction("Re-arm VYUK's hands (failsafe)")
                self.tray_rearm_action.setEnabled(False)
                self.tray_rearm_action.triggered.connect(self._rearm_failsafe)
                # v5.57 (redo): a real menu — brain choice, Doctor,
                # and Settings, without opening the window first.
                brain_menu = menu.addMenu("Brain")
                self.tray_brain_cloud_action = brain_menu.addAction(
                    "Gemini Live")
                self.tray_brain_cloud_action.setCheckable(True)
                self.tray_brain_cloud_action.triggered.connect(
                    lambda: self._on_engine_segment_clicked("gemini"))
                self.tray_brain_local_action = brain_menu.addAction(
                    "On this PC")
                self.tray_brain_local_action.setCheckable(True)
                self.tray_brain_local_action.triggered.connect(
                    lambda: self._on_engine_segment_clicked("local"))
                menu.aboutToShow.connect(self._sync_tray_menu_state)
                self._sync_tray_menu_state()
                act_doctor = menu.addAction("Doctor")
                act_doctor.triggered.connect(lambda: self._show_page(7))
                act_settings = menu.addAction("Settings")
                act_settings.triggered.connect(lambda: self._show_page(4))
                act_quit = menu.addAction(
                    "Quit " + self._tray_name().replace("&", "&&"))
                self.tray_quit_action = act_quit
                act_quit.triggered.connect(self.close)
                tray.setContextMenu(menu)
                tray.messageClicked.connect(self._tray_open)
                tray.show()
                self.tray = tray
        except Exception:  # noqa: BLE001
            self.tray = None

    _TRAY_STATE_COLORS = {
        "LISTENING": ACCENT, "SPEAKING": ACCENT,
        "THINKING": TEXT, "CONNECTING": AMBER,
        "ERROR": DANGER, "DISCONNECTED": TEXT_MUTED,
    }


    def _tray_state_icon(self, color_hex: str):
        cache = getattr(self, "_tray_icon_cache", None)
        if cache is None:
            cache = self._tray_icon_cache = {}
        if color_hex in cache:
            return cache[color_hex]
        base = self._app_icon.pixmap(32, 32)
        if base.isNull():
            base = QPixmap(32, 32)
            base.fill(QColor(SURFACE_2))
        pm = QPixmap(base)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(BG), 2))
        painter.setBrush(QColor(color_hex))
        painter.drawEllipse(QRectF(19, 19, 11, 11))
        painter.end()
        icon = QIcon(pm)
        cache[color_hex] = icon
        return icon


    def _sync_tray_menu_state(self):
        name = self._tray_name().replace("&", "&&")
        for attr, prefix in (("tray_open_action", "Open "),
                             ("tray_quit_action", "Quit ")):
            action = getattr(self, attr, None)
            if action is not None:
                try:
                    action.setText(prefix + name)
                except Exception:
                    pass
        connect_action = getattr(
            self, "tray_connect_action", None)
        connected = getattr(self, "_connected", None)
        if connect_action is not None and isinstance(
                connected, bool):
            try:
                connect_action.setText(
                    "Disconnect" if connected else "Connect")
            except Exception:
                pass
        for attr, key in (
                ("tray_mini_action", "presence/mini_orb"),
                ("tray_strip_action", "presence/status_strip")):
            action = getattr(self, attr, None)
            if action is not None:
                try:
                    checked = qsettings_get(
                        key, settings=self.settings) is True
                    if action.isChecked() != checked:
                        action.setChecked(checked)
                except Exception:
                    continue
        mute_action = getattr(self, "tray_mute_action", None)
        if mute_action is not None:
            muted = None
            button = getattr(self, "btn_mute", None)
            if button is not None:
                try:
                    muted = button.isChecked() is True
                except Exception:
                    muted = None
            if muted is None:
                try:
                    from voice_assistant.core.gui_facade import (
                        audio_manager)
                    muted = audio_manager.is_muted is True
                except Exception:
                    muted = False
            try:
                if mute_action.isChecked() != muted:
                    mute_action.setChecked(muted)
            except Exception:
                pass
        engine = None
        brain_engine = getattr(self, "_brain_engine", None)
        if callable(brain_engine):
            try:
                engine = brain_engine()
            except Exception:
                engine = None
        for attr, wanted in (
                ("tray_brain_cloud_action", "gemini"),
                ("tray_brain_local_action", "local")):
            action = getattr(self, attr, None)
            if action is not None:
                checked = engine == wanted
                try:
                    if action.isChecked() != checked:
                        action.setChecked(checked)
                except Exception:
                    pass

    def _update_tray_state(self, upper: str):
        tray = getattr(self, "tray", None)
        if tray is None:
            return
        clauses = []
        if isinstance(upper, str):
            tokens = []
            word = ""
            for ch in upper.upper():
                if ch.isalpha():
                    word += ch
                elif ch in ",;:":
                    if word:
                        tokens.append(word)
                        word = ""
                    clauses.append(tokens)
                    tokens = []
                elif word:
                    tokens.append(word)
                    word = ""
            if word:
                tokens.append(word)
            clauses.append(tokens)
        present = set()
        negators = ("NOT", "NO", "NEVER", "ISNT", "ISN", "ARENT",
                    "AREN", "DON", "WON", "DIDN", "DOESN", "WASN",
                    "WEREN", "HAVEN", "HASN", "COULDN", "SHOULDN",
                    "WOULDN", "AINT")
        for clause in clauses:
            if "BUT" in clause:
                parts = [[]]
                for token in clause:
                    if token == "BUT":
                        parts.append([])
                    else:
                        parts[-1].append(token)
            else:
                parts = [clause]
            for tokens in parts:
                for index, token in enumerate(tokens):
                    window = tokens[max(0, index - 3):index]
                    if any(word in negators for word in window):
                        if token == "CONNECTED":
                            present.add("DISCONNECTED")
                        continue
                    present.add(token)
        if "RECONNECTING" in present:
            present.add("CONNECTING")
        if "DISCONNECTING" in present:
            present.add("DISCONNECTED")
        precedence = ("ERROR", "DISCONNECTED", "CONNECTING",
                      "THINKING", "SPEAKING", "LISTENING")
        color = ACCENT
        label = "Ready"
        for key in precedence:
            if key in present:
                color = self._TRAY_STATE_COLORS[key]
                label = key.capitalize()
                break
        tray.setIcon(self._tray_state_icon(color))
        tray.setToolTip(f"{self._tray_name()} — {label}")
        connect_action = getattr(self, "tray_connect_action", None)
        if connect_action is not None:
            live = label in ("Listening", "Speaking", "Thinking",
                             "Connecting")
            connect_action.setText("Disconnect" if live else "Connect")


    def _tray_open(self):
        self.show()
        self.raise_()
        self.activateWindow()
