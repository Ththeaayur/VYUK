"""Cost ledger surface (GAPS-27, M-V9).

The cost ledger (core/cost_ledger) was wired into all three
brains but had no reader in gui/ — spend was recorded and
invisible. This module is the read side: cost_summary() (the
ledger's summary + recent turns, as plain data) and the
read-only dialog that renders it. Surfaced from Settings
(gui/window_settings_advcards, next to the Activity feed
button). The surface never writes, never records a turn, and
never changes a cap — it only shows what the ledger already
holds.

Like gui/window_activity, this module imports no Qt at the
top: pure functions first, dialog builders (lazy Qt) at the
bottom.
"""

from __future__ import annotations
from .plain_error import plain_error_text

__all__ = ["cost_summary", "render_cost_text", "build_cost_dialog"]


def _cost_ledger_mod():
    """The core/cost_ledger module, or None when absent /
    unimportable. Never raises. Reached through the GUI facade
    (core/gui_facade — GUI files never import core directly)."""
    try:
        from voice_assistant.core.gui_facade import cost_ledger

        return cost_ledger
    except Exception:  # noqa: BLE001
        return None


def cost_summary(db_path=None, limit=20):
    """{"available", "summary", "recent_turns", "error"}: the
    ledger's summary() (spend today/month, caps, by-brain) plus
    the newest turns (CostLedger.recent_turns). `db_path` None
    means the ledger's default location. Never raises."""
    mod = _cost_ledger_mod()
    if mod is None:
        return {"available": False, "summary": {}, "recent_turns": [],
                "error": "cost ledger not available yet"}
    try:
        ledger = mod.CostLedger(db_path=db_path) \
            if db_path is not None else mod.CostLedger()
        try:
            summary = ledger.summary()
            turns = ledger.recent_turns(int(limit))
        finally:
            ledger.close()
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "summary": {}, "recent_turns": [],
                "error": plain_error_text(exc)}
    return {"available": True, "summary": summary,
            "recent_turns": turns, "error": None}


def render_cost_text(view):
    """A cost summary as plain display text. Never raises.

    Currency is 2-decimal (``$0.00``) — the old 4-decimal
    ``$0.0000`` dumps are presentation, not data.
    """
    try:
        if not view.get("available"):
            return ("Not yet available: "
                    + str(view.get("error") or "cost ledger "
                                              "not available yet"))
        from .design_system.cards import format_usd

        summary = view.get("summary") or {}
        today = summary.get("spend_today_usd") or 0
        month = summary.get("spend_month_usd") or 0
        day_cap = summary.get("daily_cap_usd")
        month_cap = summary.get("monthly_cap_usd")
        lines = [
            f"Spend today: {format_usd(today)} "
            + (f"(cap {format_usd(day_cap)})" if day_cap
               else "(no daily cap set)"),
            f"Spend this month: {format_usd(month)} "
            + (f"(cap {format_usd(month_cap)})" if month_cap
               else "(no monthly cap set)"),
        ]
        for row in summary.get("by_brain") or []:
            lines.append(
                f"{row.get('brain', '')} "
                f"[{row.get('measurement', '')}]: "
                f"{row.get('turns', 0)} turn(s), "
                f"{format_usd(row.get('cost_usd') or 0)}")
        turns = view.get("recent_turns") or []
        if not turns:
            lines.append("No turns recorded yet.")
        for turn in turns:
            cost = turn.get("cost_usd")
            cost_text = (format_usd(cost)
                         if isinstance(cost, (int, float))
                         else "cost n/a")
            lines.append(
                f"{turn.get('day', '')} {turn.get('brain', '')} · "
                f"{turn.get('model', '')} · "
                f"{turn.get('prompt_tokens', 0)}+"
                f"{turn.get('completion_tokens', 0)} tokens · "
                f"{cost_text} [{turn.get('measurement', '')}]")
        return "\n".join(lines)
    except Exception:  # noqa: BLE001
        return "Not yet available."


# ---------------------------------------------------------------------------
# Dialog builder — Qt imported lazily here (see window_activity
# for the pattern). Returns (dialog, widgets) without exec()ing.
# ---------------------------------------------------------------------------

def build_cost_dialog(parent=None, db_path=None):
    """The cost ledger dialog: a real dashboard, not a text dump.

    Hero number (spend today, display type) + spend-vs-cap bar +
    per-brain cards + the recent turns as a real table (2-decimal
    dollars). Read-only. Returns (dialog, widgets); ``widgets``
    keeps the old keys (``status``, ``view``, ``refresh``,
    ``close``, ``fill``) — ``view`` is now the cards container,
    not a QListWidget.
    """
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import (
        QAbstractItemView,
        QDialog,
        QGridLayout,
        QHBoxLayout,
        QHeaderView,
        QLabel,
        QProgressBar,
        QPushButton,
        QScrollArea,
        QTableWidget,
        QTableWidgetItem,
        QVBoxLayout,
        QWidget,
    )
    from voice_assistant.gui.design_system.cards import (
        Card,
        HeroCard,
        format_usd,
    )
    from voice_assistant.gui.design_system.empty import EmptyState
    from voice_assistant.gui.design_system.error_state import ErrorState
    from voice_assistant.gui.style import DIALOG_STYLE

    dlg = QDialog(parent)
    dlg.setWindowTitle("Cost ledger")
    dlg.setStyleSheet(DIALOG_STYLE)
    dlg.resize(760, 560)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(20, 20, 20, 16)
    lay.setSpacing(10)
    status = QLabel("")
    status.setObjectName("muted")
    status.setWordWrap(True)
    lay.addWidget(status)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    view = QWidget()
    content = QVBoxLayout(view)
    content.setContentsMargins(0, 0, 0, 0)
    content.setSpacing(16)
    scroll.setWidget(view)
    lay.addWidget(scroll, stretch=1)

    hero = HeroCard(value="$0.00", label="Spend today",
                    sub="This month $0.00")
    content.addWidget(hero)
    cap_card = Card(title="Daily cap")
    cap_row = QHBoxLayout()
    cap_row.setContentsMargins(0, 0, 0, 0)
    cap_bar = QProgressBar()
    cap_bar.setAccessibleName("Daily cap used")
    cap_bar.setRange(0, 1000)
    cap_bar.setValue(0)
    cap_bar.setTextVisible(False)
    cap_bar.setFixedHeight(10)
    cap_row.addWidget(cap_bar, stretch=1)
    cap_label = QLabel("")
    cap_label.setObjectName("muted")
    cap_row.addWidget(cap_label)
    cap_card.content_layout().addLayout(cap_row)
    content.addWidget(cap_card)
    brains_card = Card(title="Spend by brain")
    brains_grid = QGridLayout()
    brains_grid.setContentsMargins(0, 0, 0, 0)
    brains_grid.setHorizontalSpacing(16)
    brains_grid.setVerticalSpacing(8)
    brains_card.content_layout().addLayout(brains_grid)
    content.addWidget(brains_card)
    turns_card = Card(title="Recent turns")
    turns_table = QTableWidget(0, 4)
    turns_table.setAccessibleName("Recent turns")
    turns_table.setHorizontalHeaderLabels(
        ["Day", "Brain · model", "Tokens", "Cost"])
    turns_table.horizontalHeader().setSectionResizeMode(
        1, QHeaderView.ResizeMode.Stretch)
    turns_table.setEditTriggers(
        QAbstractItemView.EditTrigger.NoEditTriggers)
    turns_table.setSelectionMode(
        QAbstractItemView.SelectionMode.NoSelection)
    turns_table.verticalHeader().setVisible(False)
    turns_card.content_layout().addWidget(turns_table)
    turns_empty = EmptyState(
        headline="No turns recorded yet",
        sentence="Spend appears here once VYUK has taken a turn "
                 "that costs something.")
    turns_card.content_layout().addWidget(turns_empty)
    content.addWidget(turns_card)
    error = ErrorState(
        headline="Cost ledger unavailable",
        sentence="VYUK couldn't read the cost ledger. Your spend "
                 "is still being recorded — this is only the "
                 "reading of it.",
        fix_label="Try again")
    error.hide()
    content.addWidget(error)
    content.addStretch(1)

    btn_row = QHBoxLayout()
    btn_row.addStretch(1)
    btn_refresh = QPushButton("Refresh")
    btn_close = QPushButton("Close")
    btn_row.addWidget(btn_refresh)
    btn_row.addWidget(btn_close)
    btn_close.setDefault(True)
    lay.addLayout(btn_row)

    def _fill():
        result = cost_summary(db_path=db_path)
        if not result.get("available"):
            status.setText("Cost ledger: unavailable.")
            error.set_headline("Cost ledger unavailable")
            error.set_sentence(str(result.get("error") or
                                   "The ledger could not be read."))
            error.show()
            hero.set_value("$0.00")
            hero.set_sub("This month $0.00")
            cap_bar.setValue(0)
            cap_label.setText("")
            return
        error.hide()
        summary = result.get("summary") or {}
        today = summary.get("spend_today_usd") or 0
        month = summary.get("spend_month_usd") or 0
        day_cap = summary.get("daily_cap_usd") or 0
        status.setText(
            f"Spend today {format_usd(today)} / "
            f"month {format_usd(month)}.")
        hero.set_value(format_usd(today))
        hero.set_sub(
            f"This month {format_usd(month)} · "
            + (f"daily cap {format_usd(day_cap)}" if day_cap
               else "no daily cap set"))
        if day_cap:
            frac = min(1.0, float(today) / float(day_cap))
            cap_bar.setValue(int(frac * 1000))
            cap_label.setText(
                f"{format_usd(today)} of {format_usd(day_cap)} "
                f"({frac * 100:.0f}%)")
        else:
            cap_bar.setValue(0)
            cap_label.setText(f"{format_usd(today)} · no daily cap set")
        while brains_grid.count():
            item = brains_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        rows = summary.get("by_brain") or []
        if not rows:
            brains_grid.addWidget(
                QLabel("No spend by brain yet today."), 0, 0)
        for i, row in enumerate(rows):
            name = QLabel(str(row.get("brain") or ""))
            font = name.font()
            font.setWeight(QFont.Weight.DemiBold)
            name.setFont(font)
            brains_grid.addWidget(name, i, 0)
            brains_grid.addWidget(QLabel(
                f"{row.get('turns', 0)} turn(s) · "
                f"{row.get('model', '')}"), i, 1)
            brains_grid.addWidget(QLabel(
                format_usd(row.get("cost_usd") or 0)), i, 2)
        turns = result.get("recent_turns") or []
        turns_table.setRowCount(len(turns))
        for i, turn in enumerate(turns):
            cost = turn.get("cost_usd")
            turns_table.setItem(i, 0, QTableWidgetItem(
                str(turn.get("day") or "")))
            turns_table.setItem(i, 1, QTableWidgetItem(
                f"{turn.get('brain', '')} · {turn.get('model', '')}"))
            turns_table.setItem(i, 2, QTableWidgetItem(
                f"{turn.get('prompt_tokens', 0)}+"
                f"{turn.get('completion_tokens', 0)}"))
            turns_table.setItem(i, 3, QTableWidgetItem(
                format_usd(cost)
                if isinstance(cost, (int, float)) else "cost n/a"))
        turns_table.setVisible(bool(turns))
        turns_empty.setVisible(not turns)

    error.fix_requested.connect(_fill)
    btn_refresh.clicked.connect(_fill)
    btn_close.clicked.connect(dlg.accept)
    _fill()
    widgets = {"status": status, "view": view,
               "refresh": btn_refresh, "close": btn_close,
               "fill": _fill, "hero": hero, "turns_table": turns_table}
    return dlg, widgets
