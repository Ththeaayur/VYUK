"""U9 — Progress report panel (tutor programme, 2026-11-08).

The GUI surface for the tutor progress report, in the settled home.
This widget renders an assembled report dict from
``core.brain.progress_report`` only — it holds no store, no model,
no scheduler, no write handle of any kind. Every string it shows
comes from that dict; it never reads the tutor records itself.

Placement: the panel is a child of the settled home's docked chat
panel (``gui/window_shell_assistant.py`` inserts it, hidden until
a report is shown — mirroring the U6 lesson panel). It is NOT a
top-level window, NOT a dialog, and it does not redesign Home or
touch Aura. The premium bar applies: plain stack, themed object
names, no debug-overlay look.

The clear button: the panel exposes the clear, it does not perform
it. The button is disabled until a driver sets a handler with
``set_clear_handler``; pressing it calls the handler exactly once.
The handler (the tutor session driver) owns the confirmation, the
``clear_tutor_records`` call, and the refresh. The panel itself
never deletes anything.
"""

from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QLabel,
    QPushButton,
)

from .design_system.cards import Card
from .style import TEXT, TEXT_MUTED
from .style_tokens import TYPE_BODY, TYPE_SECTION

def _is_valid_report(report) -> bool:
    """True when a report dict has every field show_report reads,
    in the shape it reads it (D-24). Anything else is a bad report:
    the panel clears instead of raising in the slot — the caller
    promises "a bad report is a no-op"."""
    if not isinstance(report, dict) or not report.get("ok"):
        return False
    totals = report.get("totals")
    if not isinstance(totals, dict):
        return False
    if not all(k in totals for k in
               ("skills", "mastered", "evidence", "correct", "wrong",
                "transfers")):
        return False
    speed = report.get("learning_speed")
    if not isinstance(speed, dict):
        return False
    if not all(k in speed for k in
               ("span_days", "evidence_per_day", "transfers_per_day",
                "span_start", "span_end")):
        return False
    skills = report.get("skills")
    if not isinstance(skills, list):
        return False
    for skill in skills:
        if not isinstance(skill, dict):
            return False
        if not all(k in skill for k in
                   ("skill_id", "mastered", "p", "evidence",
                    "transfers")):
            return False
    if not isinstance(report.get("due_now"), list):
        return False
    if not isinstance(report.get("due_24h"), list):
        return False
    weakest = report.get("weakest")
    if not isinstance(weakest, list):
        return False
    for w in weakest:
        if not isinstance(w, dict):
            return False
        if "skill_id" not in w:
            return False
        if not isinstance(w.get("p"), (int, float)):
            return False
    misc = report.get("misconceptions")
    if not isinstance(misc, dict):
        return False
    named = misc.get("named")
    unclassified = misc.get("unclassified")
    if not isinstance(named, list) or not isinstance(unclassified, list):
        return False
    for e in named:
        if not isinstance(e, dict) or "name" not in e:
            return False
    for g in unclassified:
        if not isinstance(g, dict):
            return False
        if "skill" not in g or "count" not in g:
            return False
    return True



class ProgressReportPanel(Card):
    """Renders an assembled progress report dict, nothing else.

    P4 (§5): a real card surface (the one Card, level 1) with a
    16px section title — the old panel was a bare stack where the
    title and every line were the same weight, so the report read
    as one undifferentiated block. The totals line is body ink;
    the section lines are muted body.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._report = None
        self._clear_handler = None
        # P4 (ledger): ONE stylesheet for the whole panel, with
        # descendant selectors. Sizes ride QFont, not the sheet.
        # Appended to the Card sheet, never replacing it.
        self.setStyleSheet(self.styleSheet() +
            "QLabel#reportTitle { color: %s; }"
            "QLabel#reportOverall { color: %s; }"
            "QLabel#reportSpeed { color: %s; }"
            "QLabel#reportSkills { color: %s; }"
            "QLabel#reportDue { color: %s; }"
            "QLabel#reportWeakest { color: %s; }"
            "QLabel#reportMisconceptions { color: %s; }"
            % (TEXT, TEXT, TEXT_MUTED, TEXT_MUTED, TEXT_MUTED,
               TEXT_MUTED, TEXT_MUTED))
        layout = self.content_layout()
        layout.setSpacing(6)

        self.title_lbl = QLabel("Progress report")
        self.title_lbl.setObjectName("reportTitle")
        font = self.title_lbl.font()
        font.setPointSizeF(TYPE_SECTION)
        font.setWeight(QFont.Weight.DemiBold)
        self.title_lbl.setFont(font)
        layout.addWidget(self.title_lbl)

        self.overall_lbl = QLabel("")
        self.overall_lbl.setObjectName("reportOverall")
        self.overall_lbl.setWordWrap(True)
        font = self.overall_lbl.font()
        font.setPointSizeF(TYPE_BODY)
        font.setWeight(QFont.Weight.DemiBold)
        self.overall_lbl.setFont(font)
        layout.addWidget(self.overall_lbl)

        self.speed_lbl = QLabel("")
        self.speed_lbl.setObjectName("reportSpeed")
        self.speed_lbl.setWordWrap(True)
        font = self.speed_lbl.font()
        font.setPointSizeF(TYPE_BODY)
        self.speed_lbl.setFont(font)
        layout.addWidget(self.speed_lbl)

        self.skills_lbl = QLabel("")
        self.skills_lbl.setObjectName("reportSkills")
        self.skills_lbl.setWordWrap(True)
        font = self.skills_lbl.font()
        font.setPointSizeF(TYPE_BODY)
        self.skills_lbl.setFont(font)
        layout.addWidget(self.skills_lbl)

        self.due_lbl = QLabel("")
        self.due_lbl.setObjectName("reportDue")
        self.due_lbl.setWordWrap(True)
        font = self.due_lbl.font()
        font.setPointSizeF(TYPE_BODY)
        self.due_lbl.setFont(font)
        layout.addWidget(self.due_lbl)

        self.weakest_lbl = QLabel("")
        self.weakest_lbl.setObjectName("reportWeakest")
        self.weakest_lbl.setWordWrap(True)
        font = self.weakest_lbl.font()
        font.setPointSizeF(TYPE_BODY)
        self.weakest_lbl.setFont(font)
        layout.addWidget(self.weakest_lbl)

        self.misconceptions_lbl = QLabel("")
        self.misconceptions_lbl.setObjectName("reportMisconceptions")
        self.misconceptions_lbl.setWordWrap(True)
        font = self.misconceptions_lbl.font()
        font.setPointSizeF(TYPE_BODY)
        self.misconceptions_lbl.setFont(font)
        layout.addWidget(self.misconceptions_lbl)

        self.clear_btn = QPushButton("Clear tutor record")
        self.clear_btn.setObjectName("reportClearBtn")
        self.clear_btn.setEnabled(False)
        self.clear_btn.clicked.connect(self._on_clear_clicked)
        layout.addWidget(self.clear_btn)

    # -- the report ----------------------------------------------------
    def show_report(self, report):
        """Render an assembled report dict. Hidden until shown."""
        if not _is_valid_report(report):
            self.clear()
            return
        self._report = report
        totals = report["totals"]
        self.overall_lbl.setText(
            f"{totals['skills']} skills, {totals['mastered']} mastered, "
            f"{totals['evidence']} evidence "
            f"({totals['correct']} right, {totals['wrong']} wrong), "
            f"{totals['transfers']} clean transfers.")
        speed = report["learning_speed"]
        if speed["span_days"] is None:
            self.speed_lbl.setText("Learning speed: no record yet.")
        else:
            self.speed_lbl.setText(
                f"Learning speed: {speed['evidence_per_day']} "
                f"evidence/day, {speed['transfers_per_day']} "
                f"transfers/day over {speed['span_days']} day(s) "
                f"({speed['span_start']} to {speed['span_end']}).")
        skill_lines = []
        for skill in report["skills"]:
            mastery = ("mastered" if skill["mastered"]
                       else f"p {skill['p']:.2f}"
                       if isinstance(skill["p"], (int, float)) else "p —")
            source = skill.get("source") or "not recorded"
            skill_lines.append(
                f"{skill['skill_id']} — {mastery}, "
                f"{skill['evidence']} evidence, "
                f"{skill['transfers']} clean transfers, "
                f"source: {source}.")
        self.skills_lbl.setText("\n".join(skill_lines)
                                if skill_lines else "(no skills yet)")
        self.due_lbl.setText(
            f"Due now: {len(report['due_now'])} skill(s). "
            f"Due in the next 24 hours: {len(report['due_24h'])} "
            "skill(s).")
        if report["weakest"]:
            self.weakest_lbl.setText(
                "Weakest: " + ", ".join(
                    f"{w['skill_id']} (p {w['p']:.2f})"
                    for w in report["weakest"]))
        else:
            self.weakest_lbl.setText(
                "Weakest: none — every recorded skill is mastered "
                "or at 0.60 or above.")
        misconceptions = report["misconceptions"]
        parts = []
        if misconceptions["named"]:
            parts.append("Known by name (counts not recorded): " +
                         ", ".join(e["name"]
                                   for e in misconceptions["named"]))
        if misconceptions["unclassified"]:
            parts.append("Not yet named: " + ", ".join(
                f"{g['skill']} ({g['count']})"
                for g in misconceptions["unclassified"]))
        self.misconceptions_lbl.setText(
            " ".join(parts) if parts else "Misconceptions: none recorded.")
        self.setVisible(True)

    def clear(self):
        """Empty the panel and hide it."""
        self._report = None
        for label in (self.overall_lbl, self.speed_lbl, self.skills_lbl,
                      self.due_lbl, self.weakest_lbl,
                      self.misconceptions_lbl):
            label.setText("")
        self.setVisible(False)

    def report(self):
        """The report currently shown, or None."""
        return self._report

    def rendered_texts(self):
        """Every text the panel currently shows (for tests: the GUI
        rendering must agree with the plain-text rendering)."""
        texts = [
            self.title_lbl.text(),
            self.overall_lbl.text(),
            self.speed_lbl.text(),
            self.skills_lbl.text(),
            self.due_lbl.text(),
            self.weakest_lbl.text(),
            self.misconceptions_lbl.text(),
            self.clear_btn.text(),
        ]
        return [t for t in texts if t]

    # -- the clear action (exposed, never performed here) --------------
    def set_clear_handler(self, handler):
        """Set the driver-owned clear handler (or None to unset).

        The button is enabled only while a handler is set. The
        handler owns the confirmation, the clear itself, and the
        refresh; this panel never touches the store.
        """
        self._clear_handler = handler
        self.clear_btn.setEnabled(handler is not None)

    def _on_clear_clicked(self):
        if self._clear_handler is not None:
            self._clear_handler()
