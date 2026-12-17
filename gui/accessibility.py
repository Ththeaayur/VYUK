from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QDateTimeEdit,
    QDial,
    QDoubleSpinBox,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTextEdit,
    QTreeWidget,
    QWidget,
)

_last_announcement = ("", False)


def last_announcement():
    return _last_announcement


def announce(text, assertive=False, widget=None):
    global _last_announcement
    message = " ".join(str(text or "").split())
    if not message:
        return False
    _last_announcement = (message, bool(assertive))
    target = widget
    if target is None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        target = app.activeWindow() if app is not None else None
        if target is None and app is not None:
            target = app
    if target is None:
        return False
    try:
        event = QAccessibleAnnouncementEvent(target, message)
        if assertive:
            event.setPoliteness(
                QAccessible.AnnouncementPoliteness.Assertive)
        QAccessible.updateAccessibility(event)
        return True
    except Exception:
        return False


def _clean_label(text):
    label = " ".join(str(text or "").split())
    label = label.rstrip(".…").strip()
    label = label.rstrip(":").strip()
    return label


def _glyph_only(text):
    return not any(ch.isalnum() for ch in str(text or ""))


def _humanised_object_name(widget):
    name = str(widget.objectName() or "").strip()
    if not name:
        return ""
    name = re.sub(r"[-_]+", " ", name)
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    name = " ".join(name.split())
    if not name or _glyph_only(name):
        return ""
    return name[0].upper() + name[1:]


def apply_accessible_name(widget):
    if not isinstance(widget, QWidget):
        return
    try:
        name = widget.accessibleName().strip()
        description = widget.accessibleDescription().strip()
        tooltip = _clean_label(widget.toolTip().splitlines()[0]) \
            if widget.toolTip().strip() else ""
        if isinstance(widget, QComboBox):
            if not description:
                label = _clean_label(name) or tooltip
                if label:
                    widget.setAccessibleDescription(label)
            return
        if isinstance(widget, (QLineEdit, QTextEdit, QPlainTextEdit)):
            if not name:
                placeholder = _clean_label(widget.placeholderText())
                if not placeholder:
                    parent = widget.parentWidget()
                    if parent is not None:
                        placeholder = _clean_label(
                            parent.accessibleName())
                if placeholder:
                    widget.setAccessibleName(placeholder)
            return
        if isinstance(widget, QAbstractButton):
            if tooltip and (not name or _glyph_only(name)) \
                    and _glyph_only(widget.text()):
                widget.setAccessibleName(tooltip)
            return
        if isinstance(widget, QProgressBar):
            if not name:
                widget.setAccessibleName(
                    tooltip or _humanised_object_name(widget)
                    or "Progress")
            return
        if isinstance(widget, QScrollArea):
            if not name and widget.focusPolicy() \
                    != Qt.FocusPolicy.NoFocus:
                widget.setAccessibleName(
                    tooltip or _humanised_object_name(widget)
                    or "Scrollable area")
            return
        if isinstance(widget, (
                QSlider, QSpinBox, QDoubleSpinBox, QDateTimeEdit,
                QDial, QListWidget, QTableWidget, QTreeWidget)):
            if not name and tooltip:
                widget.setAccessibleName(tooltip)
            return
        if widget.isWindow() and not name:
            title = _clean_label(widget.windowTitle())
            if title or tooltip:
                widget.setAccessibleName(title or tooltip)
    except Exception:
        pass


class AccessibleNameFilter(QObject):
    def eventFilter(self, watched, event):
        try:
            if event.type() in (QEvent.Type.Polish, QEvent.Type.Show):
                apply_accessible_name(watched)
        except Exception:
            pass
        return False


def install_accessibility(app):
    try:
        if app is None:
            return None
        existing = getattr(
            app, "_vyuk_accessible_name_filter", None)
        if existing is not None:
            return existing
        name_filter = AccessibleNameFilter(app)
        app.installEventFilter(name_filter)
        app._vyuk_accessible_name_filter = name_filter
        return name_filter
    except Exception:
        return None
