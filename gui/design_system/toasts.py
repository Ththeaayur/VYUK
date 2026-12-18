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


def display_text(text):
    clean = " ".join(str(text or "").split())
    if len(clean) > MAX_DISPLAY_CHARS:
        return clean[:MAX_DISPLAY_CHARS - 1].rstrip() + "…"
    return clean


def timer_ms(text, attention=False):
    extra = max(0, len(str(text or "")) - 60) * 40
    total = TOAST_MS + extra + (3000 if attention else 0)
    return min(total, MAX_TIMER_MS)


class HudToast(QWidget):
    def __init__(self, parent, text, attention=False, animate=True):
        super().__init__(
            parent,
            Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint,
        )
        self._dismissed = False
        self._attention = bool(attention)
        self._full_text = " ".join(str(text or "").split())
        if len(self._full_text) > MAX_TEXT_CHARS:
            self._full_text = (
                self._full_text[:MAX_TEXT_CHARS - 1].rstrip() + "…")
        self.setAccessibleName(self._full_text)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMaximumWidth(MAX_WIDTH)
        self.setStyleSheet(
            "background-color: %s; border: 1px solid %s; color: %s;"
            " padding: 10px 14px;" % (SURFACE_L2, AMBER if attention else LINE_STRONG, TEXT)
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        self._label = QLabel(display_text(self._full_text))
        self._label.setAccessibleName(self._full_text)
        self._label.setWordWrap(True)
        self._label.setMaximumWidth(MAX_WIDTH - 48)
        layout.addWidget(self._label)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(timer_ms(self._full_text, self._attention))
        self._timer.timeout.connect(self.dismiss)
        self._animate = animate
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
        if not self._dismissed and self.isVisible():
            self._timer.start()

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
        self._timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if not self._dismissed and self.isVisible():
            self._timer.start()
        super().leaveEvent(event)

    def set_theme(self, resolved: dict) -> None:
        try:
            surface = resolved.get("surface_l2", SURFACE_L2)
            border = AMBER if self._attention else LINE_STRONG
            self.setStyleSheet(
                "background-color: %s; border: 1px solid %s; color: %s;"
                " padding: 10px 14px;"
                % (surface,
                   readable_on(border, surface, floor=3.0),
                   readable_on(
                       resolved.get("text", TEXT), surface))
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
        width = min(self.sizeHint().width(), MAX_WIDTH)
        if parent is not None:
            corner = parent.mapToGlobal(parent.rect().topRight())
            self.move(corner.x() - width - 12, corner.y() + 12)
        else:
            screen = QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                self.move(avail.right() - width - 12, avail.top() + 12)

    def show_at_parent_corner(self):
        if not self._full_text:
            self.dismiss()
            return False
        parent = self.parentWidget()
        if parent is not None and not parent.isVisible():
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
        self._timer.start()
        return True
