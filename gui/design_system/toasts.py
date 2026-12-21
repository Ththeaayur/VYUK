import time

from PySide6.QtCore import QEvent, QPropertyAnimation, Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from ..accessibility import announce
from ..style import AMBER, LINE_STRONG, SURFACE_L2, TEXT
from .palette import readable_on
from .motion import TOAST_MS

MAX_WIDTH = 360
MAX_DISPLAY_CHARS = 300
MAX_TEXT_CHARS = 1000
MAX_TIMER_MS = 15000


_FORMAT_CHARS = frozenset(
    "\u00ad\u061c\u180e\u200b\u200c\u200d\u200e\u200f"
    "\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067"
    "\u2068\u2069\u206a\u206b\u206c\u206d\u206e\u206f\ufeff")


def _plain_text(text):
    if not isinstance(text, str):
        return ""
    clean = "".join(
        ch for ch in text
        if ch not in _FORMAT_CHARS
        and not 0x7f <= ord(ch) <= 0x9f
        and not 0xd800 <= ord(ch) <= 0xdfff
        and not 0xe0000 <= ord(ch) <= 0xe007f)
    return " ".join(clean.split())


def display_text(text):
    clean = _plain_text(text)
    if len(clean) > MAX_DISPLAY_CHARS:
        return clean[:MAX_DISPLAY_CHARS - 1].rstrip() + "…"
    return clean


def timer_ms(text, attention=False):
    extra = max(0, len(_plain_text(text)) - 60) * 40
    total = TOAST_MS + extra + (3000 if attention is True else 0)
    return min(total, MAX_TIMER_MS)


class HudToast(QWidget):
    def __init__(self, parent, text, attention=False, animate=True):
        super().__init__(
            parent,
            Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint,
        )
        self._dismissed = False
        self._attention = attention is True
        self._full_text = _plain_text(text)
        self._shown_at = None
        self._lifetime_ms = 0
        self._hover_started = None
        self._hover_shifted_ms = 0
        if len(self._full_text) > MAX_TEXT_CHARS:
            self._full_text = (
                self._full_text[:MAX_TEXT_CHARS - 1].rstrip() + "…")
        self.setAccessibleName(self._full_text)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMaximumWidth(MAX_WIDTH)
        self.setStyleSheet(
            "background-color: %s; border: 1px solid %s; color: %s;"
            " padding: 10px 14px;" % (SURFACE_L2, AMBER if self._attention else LINE_STRONG, TEXT)
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        self._label = QLabel(display_text(self._full_text))
        self._label.setTextFormat(Qt.TextFormat.PlainText)
        self._label.setAccessibleName(self._full_text)
        self._label.setWordWrap(True)
        self._label.setMaximumWidth(MAX_WIDTH - 48)
        layout.addWidget(self._label)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(timer_ms(self._full_text, self._attention))
        self._timer.timeout.connect(self.dismiss)
        self._animate = animate is True
        self._animation = None
        self.on_dismiss = None
        if parent is not None:
            parent.installEventFilter(self)

    def dismiss(self) -> None:
        if self._dismissed:
            return
        self._dismissed = True
        self._timer.stop()
        parent = self.parentWidget()
        if parent is not None:
            parent.removeEventFilter(self)
        self.hide()
        callback = self.on_dismiss
        self.on_dismiss = None
        self.deleteLater()
        if callback is not None:
            try:
                callback(self)
            except Exception:
                pass

    def restart(self) -> None:
        if self._dismissed or not self.isVisible():
            return
        remaining = self._remaining_lifetime_ms()
        if remaining is None:
            self._timer.start()
        elif remaining > 0:
            self._timer.start(
                min(self._timer.interval(), remaining))
        else:
            self.dismiss()

    def _remaining_lifetime_ms(self):
        if self._shown_at is None or not self._lifetime_ms:
            return None
        elapsed = (time.monotonic() - self._shown_at) * 1000
        return int(self._lifetime_ms - elapsed)

    def eventFilter(self, watched, event):
        if watched is self.parentWidget() and not getattr(
                self, "_dismissed", True):
            kind = event.type()
            if kind in (QEvent.Type.Hide, QEvent.Type.WindowStateChange):
                if not watched.isVisible() or watched.isMinimized():
                    self.dismiss()
            elif kind in (QEvent.Type.Resize, QEvent.Type.Move):
                if self.isVisible():
                    self._place()
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event):
        self.dismiss()
        event.accept()

    def enterEvent(self, event):
        if self._dismissed or not self.isVisible():
            super().enterEvent(event)
            return
        self._timer.stop()
        if self._hover_started is None:
            self._hover_started = time.monotonic()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._hover_started is not None:
            hovered = time.monotonic() - self._hover_started
            self._hover_started = None
            if self._shown_at is not None and self._lifetime_ms \
                    and hovered > 0:
                elapsed_ms = (time.monotonic()
                              - self._shown_at) * 1000
                room_ms = max(0, min(
                    self._lifetime_ms - self._hover_shifted_ms,
                    elapsed_ms))
                shift_ms = min(hovered * 1000, room_ms)
                self._hover_shifted_ms += shift_ms
                self._shown_at += shift_ms / 1000
        self.restart()
        super().leaveEvent(event)

    def set_theme(self, resolved: dict) -> None:
        try:
            if not isinstance(resolved, dict):
                resolved = {}
            surface = resolved.get("surface_l2", SURFACE_L2)
            if not isinstance(surface, str) or not (
                    len(surface) in (4, 7, 9)
                    and surface.startswith("#")
                    and all(ch in "0123456789abcdefABCDEF"
                            for ch in surface[1:])):
                surface = SURFACE_L2
            text_color = resolved.get("text", TEXT)
            if not isinstance(text_color, str) or not (
                    len(text_color) in (4, 7, 9)
                    and text_color.startswith("#")
                    and all(ch in "0123456789abcdefABCDEF"
                            for ch in text_color[1:])):
                text_color = TEXT
            border = AMBER if self._attention else LINE_STRONG
            self.setStyleSheet(
                "background-color: %s; border: 1px solid %s; color: %s;"
                " padding: 10px 14px;"
                % (surface,
                   readable_on(border, surface, floor=3.0),
                   readable_on(text_color, surface))
            )
        except Exception:
            pass

    @property
    def attention(self):
        return self._attention

    @property
    def text(self):
        return self._full_text

    def _place(self):
        parent = self.parentWidget()
        width = min(max(self.sizeHint().width(), 1), MAX_WIDTH)
        if parent is not None:
            corner = parent.mapToGlobal(parent.rect().topRight())
            x = corner.x() - width - 12
            y = corner.y() + 12
        else:
            screen = QApplication.primaryScreen()
            if screen is None:
                return
            avail = screen.availableGeometry()
            x = avail.right() - width - 12
            y = avail.top() + 12
        screen = QApplication.screenAt(
            parent.mapToGlobal(parent.rect().center())
            if parent is not None else self.pos())
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            height = min(max(self.sizeHint().height(), 1),
                         avail.height())
            x = min(max(x, avail.left()),
                    max(avail.left(), avail.right() - width + 1))
            y = min(max(y, avail.top()),
                    max(avail.top(), avail.bottom() - height + 1))
        self.move(x, y)

    def show_at_parent_corner(self):
        if self._dismissed:
            return False
        if self._shown_at is not None and self.isVisible():
            return True
        if not self._full_text:
            self.dismiss()
            return False
        parent = self.parentWidget()
        if parent is not None and (
                not parent.isVisible() or parent.isMinimized()):
            self.dismiss()
            return False
        self._place()
        self.show()
        announce(self._full_text, assertive=self._attention,
                 widget=parent if parent is not None else self)
        if self._animate:
            start = self.pos()
            start.setX(start.x() + 16)
            self._animation = QPropertyAnimation(self, b"pos", self)
            self._animation.setDuration(180)
            self._animation.setStartValue(start)
            self._animation.setEndValue(self.pos())
            self._animation.start()
        self._shown_at = time.monotonic()
        self._lifetime_ms = self._timer.interval() * 2
        self._timer.start()
        return True
