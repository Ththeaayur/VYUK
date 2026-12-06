"""Hands-free mode — Home surface widgets (Build Phase 7).

The GUI half of ``core/hands_free.py``: the explicit on-screen
switch that enters the mode, the visible mode pill/badge, and
the simplified Home surface (large text, few big buttons, high
contrast).

Wiring rules (plan §0 + Phase 7):

- The switch is a checkable on-screen button in the Home
  header cluster (``gui/window_home_hud.py``). The switch's
  clicked handler passes ``source="gui-switch"``; the only
  other entry is the confirm-gated ``enter_hands_free`` funnel
  tool, which passes ``source="voice-confirmed"`` after the
  owner says an explicit yes (Wave 4e, W-04, D-04).
- While the mode is on, the badge pill is visible and says the
  mode is on, and the busy Home columns hide behind the
  simplified panel. Exiting — switch, panel Exit button, or
  voice ("exit hands-free mode") — restores normal Home:
  panel hides, columns show again, badge hides.
- The panel's buttons route to EXISTING paths only. "Call"
  routes to the existing SIP voice-agent path; this module
  builds no dialer and no new calling integration. Buttons
  invoke callbacks supplied by the window (mic, calendar,
  messages, call, help) — this module invents no behaviour
  of its own.
- High contrast + large text come from the spec in
  ``core/hands_free.py`` (``hands_free_surface``), which the
  panel renders; the accessibility descriptors behind the
  surface stay descriptors-only (``hands_free_surface_description``).

Everything here is guarded: a build failure must never break
window boot (the Home HUD wraps its build in try/except, and
the switch/panel builders here never raise).
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .style_tokens import (
    BLACK,
    HANDS_FREE_CHECKED,
    HANDS_FREE_PRESSED,
    WHITE,
)

__all__ = [
    "build_hands_free_switch",
    "build_hands_free_panel",
]


def build_hands_free_switch(parent, on_toggle):
    """The explicit, deliberate on-screen switch for the mode.

    A checkable "Hands-free" pill in the Home header cluster.
    ``on_toggle(checked: bool)`` runs on click. Returns the
    button. Never raises.
    """
    try:
        switch = QPushButton("Hands-free", parent)
        switch.setObjectName("homeHandsFreePill")
        switch.setCheckable(True)
        switch.setToolTip(
            "Hands-free mode — simplified Home, wake word on. "
            "Switch on from the screen only; voice can never "
            "switch it on. Say \"exit hands-free mode\" to leave.")
        switch.setStyleSheet(
            "QPushButton { color: %s; background: %s;"
            " border: 2px solid %s; border-radius: 13px;"
            " padding: 3px 10px; font-size: 12px; font-weight: 600; }"
            "QPushButton:checked { color: %s; background: %s;"
            " border-color: %s; }"
            % (BLACK, WHITE, BLACK, WHITE, HANDS_FREE_CHECKED,
               HANDS_FREE_CHECKED))
        switch.clicked.connect(
            lambda checked: _safe_call(on_toggle, checked))
        return switch
    except Exception:  # noqa: BLE001 — a switch failure never breaks Home
        return None


def build_hands_free_panel(parent, state, actions=None):
    """The simplified Home surface for the mode.

    ``state`` is a ``core.hands_free.HandsFreeState``; ``actions``
    maps button ids ("speak", "calendar", "messages", "call",
    "help", "exit") to callables the window supplies — each
    routing to an EXISTING path. The panel shows the mode badge
    pill ("Hands-free mode is ON"), the wake status line, and
    the essential few big buttons at 20 pt on a high-contrast
    surface. Hidden until the mode is entered. Returns the
    panel widget, or None on failure (never raises).
    """
    try:
        from core.hands_free import hands_free_surface, wake_status_line

        spec = hands_free_surface()
        actions = actions or {}
        panel = QWidget(parent)
        panel.setObjectName("handsFreePanel")
        panel.setVisible(False)
        panel.setStyleSheet(
            "QWidget#handsFreePanel { background: %s; }"
            "QLabel { color: %s; }"
            % (spec["background"], spec["text"]))
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        badge = QLabel(spec["badge_text"], panel)
        badge.setObjectName("handsFreeBadge")
        badge.setStyleSheet(
            "QLabel { color: %s; background: %s;"
            " border-radius: 16px; padding: 8px 16px;"
            " font-size: %dpx; font-weight: 700; }"
            % (WHITE, HANDS_FREE_CHECKED, spec["font_pt"]))
        badge.setAlignment(Qt.AlignCenter)
        layout.addWidget(badge)
        panel._hands_free_badge = badge

        wake_line = QLabel(wake_status_line(state), panel)
        wake_line.setObjectName("handsFreeWakeLine")
        wake_line.setStyleSheet(
            "QLabel { font-size: %dpx; }" % (spec["font_pt"] - 2))
        wake_line.setAlignment(Qt.AlignCenter)
        wake_line.setWordWrap(True)
        layout.addWidget(wake_line)
        panel._hands_free_wake_line = wake_line

        buttons = {}
        for button in spec["buttons"]:
            btn = QPushButton(button["label"], panel)
            btn.setObjectName("handsFreeButton_%s" % button["id"])
            btn.setMinimumHeight(spec["button_min_height_px"])
            btn.setToolTip(button["routes_to"])
            btn.setStyleSheet(
                "QPushButton { color: %s; background: %s;"
                " border: 3px solid %s; border-radius: 12px;"
                " font-size: %dpx; font-weight: 700; }"
                "QPushButton:pressed { background: %s; }"
                % (spec["text"], spec["background"],
                   spec["accent"], spec["font_pt"],
                   HANDS_FREE_PRESSED))
            action = actions.get(button["id"])
            if action is not None:
                btn.clicked.connect(
                    lambda _checked=False, _a=action: _safe_call(_a))
            layout.addWidget(btn)
            buttons[button["id"]] = btn
        panel._hands_free_buttons = buttons
        return panel
    except Exception:  # noqa: BLE001 — a panel failure never breaks Home
        return None


def _safe_call(fn, *args):
    """Call a callback, swallowing failures — a button action
    must never crash the window."""
    try:
        fn(*args)
    except Exception:  # noqa: BLE001 — button actions never raise
        pass
