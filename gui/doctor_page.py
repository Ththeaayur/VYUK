"""v5.57 (redo): the Doctor page — VYUK's health at a glance.

Runs the existing doctor.py checks (untouched) in a worker thread,
captures their printed report verbatim, and renders it as: a status
hero (healthy / needs attention / broken), one card per warning or
failure, and the full text report one disclosure away.

Next steps are the doctor's own words first: a finding's `fix:` line
is shown on its card as the next step. Where a fix names a place
VYUK can open (her brain choice, her voice settings, the on-PC brain
download), the card also gets a button that opens it — navigation
only, no new behaviour. Findings with no fix line and no mapping
show their detail and point at the full report; nothing is invented.
"""
import datetime
import os
import re
import shutil
import subprocess
import sys
import time

from PySide6.QtCore import QThread, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .plain_error import plain_display_text, plain_error_text
from .design_system.cards import Card
from .design_system.dialogs import HudDialog
from .design_system.flowlayout import FlowLayout
from .icons import make_icon
from .style import (
    TYPE_CARD_TITLE,
    # Command Deck Phase E: Doctor carries no colour literals —
    # finding severities are the role colours.
    BG,
    DISPLAY_FONT_STACK,
    first_font_family,
    TEXT,
    LINE_SUBTLE,
    SELECTION_BG,
    OK,
    AMBER,
    DANGER,
    RADIUS_BTN,
)
from .style_tokens import TYPE_DISPLAY, TYPE_SECTION

# GUI split #1 INTENTIONAL: worker extracted to doctor_worker.py.
from .doctor_worker import _DoctorWorker
from voice_assistant.core.gui_facade import qsettings_get, qsettings_set

_HEALTHY = OK
_ATTENTION = AMBER
_BROKEN = DANGER


# UI Phase 4 (D-P4-17): the six finding categories, in the
# order the page renders them inside each severity. The
# checkbox labels are the same words, title-cased for the
# picker ("Model / provider" reads better than the bare
# "model/provider" key).
_CATEGORY_ORDER = ("connectivity", "permissions", "installation",
                   "model/provider", "runtime", "recovery")
_CATEGORY_LABELS = {
    "connectivity": "Connectivity",
    "permissions": "Permissions",
    "installation": "Installation",
    "model/provider": "Model / provider",
    "runtime": "Runtime",
    "recovery": "Recovery",
}
_RUN_SELECTION_KEY = "doctor/run_selection"


def _category_check_counts() -> dict:
    """Checks per category, from doctor._CHECK_CATEGORIES.

    Fix round (F-P4-03, 2026-11-26): the category tiles carry
    their count. Read from the same table the suite asserts
    covers _CHECKS exactly, so the counts cannot drift from the
    checks. An unimportable doctor module reads as no counts —
    the tiles fall back to plain labels, never a wrong number.
    """
    try:
        from voice_assistant import doctor as _doctor
    except Exception:  # noqa: BLE001 — test path second
        try:
            import doctor as _doctor
        except Exception:  # noqa: BLE001 — no counts
            return {}
    try:
        from collections import Counter
        return dict(Counter(_doctor._CHECK_CATEGORIES.values()))
    except Exception:  # noqa: BLE001 — no counts
        return {}


def _redact_report_text(text: str) -> str:
    if not isinstance(text, str) or not text:
        return ""
    from voice_assistant.core.gui_facade import (
        feedback_report as _fr)
    return _fr.redact_user_words(str(text))["redacted"]


class _RepairTypedConfirmDialog(HudDialog):
    """Typed confirmation for a destructive repair (D-P4-16) —
    the W10 reset pattern (window_pages_system.py): the user
    types the action's name exactly as the dialog shows it, and
    the confirm button stays disabled until the typed word
    matches. Cancel holds the default, so Enter keeps things
    as they are."""

    def __init__(self, parent=None, title="", body="", word="Repair",
                 button_text="Repair"):
        super().__init__(parent, title=title,
                         eyebrow="Destructive action",
                         severity="danger", destructive=True)
        self._word = word
        self.add_title(title, eyebrow="Destructive action")
        self.add_body(body + f"\n\nType {word} to confirm.")
        self._edit = QLineEdit(self)
        self._edit.setPlaceholderText(word)
        self.content_layout().addWidget(self._edit)
        buttons = self.add_buttons([
            ("cancel", "Cancel", "reject", True, False),
            ("confirm", button_text, "accept", False, True),
        ])
        self._confirm_btn = buttons["confirm"]
        self._confirm_btn.setEnabled(False)
        self._edit.textChanged.connect(self._on_text_changed)
        self._edit.returnPressed.connect(self._on_return_pressed)

    def _on_text_changed(self, text: str):
        self._confirm_btn.setEnabled(text.strip() == self._word)

    def _on_return_pressed(self):
        if self._confirm_btn.isEnabled():
            self.accept()


class _RepairWorker(QThread):
    """Run one repair off the GUI thread (a pip install can take
    minutes) and report its result. The repair callable takes no
    arguments and returns a dict: {"ok": bool, "evidence": str}
    — evidence names what changed, never a secret value."""

    done = Signal(dict)

    def __init__(self, parent=None, fn=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):
        try:
            result = self._fn() if self._fn is not None else {
                "ok": False, "evidence": "no repair was supplied"}
        except Exception as exc:  # noqa: BLE001 — a repair that
            # raises reports, never crashes the page
            result = {"ok": False, "evidence": f"repair raised. {plain_error_text(exc)}"}
        if not isinstance(result, dict):
            result = {"ok": False,
                      "evidence": "the repair returned an "
                                  "unreadable result"}
        self.done.emit(dict(result))


class DoctorPage(QWidget):
    """The Doctor page widget. The main window owns it; it only
    asks the window to navigate (show_settings_card) or to run an
    existing action (_setup_local_brain)."""

    # UI Phase 4 (D-P4-16, R-P4-B): the background download's
    # progress/done callbacks run on the download thread — these
    # signals hop them to the GUI thread (the window's own
    # brain_setup_progress pattern), so no widget is ever
    # touched from the worker thread.
    repair_download_progress = Signal(str)
    repair_download_done = Signal(list)

    def __init__(self, window):
        super().__init__()
        self._window = window
        self._ran = False
        self._worker = None
        # UI Phase 4 (D-P4-16): one repair at a time — a second
        # Repair click while one runs is refused, never queued.
        self._repair_running = False
        self._repair_worker = None
        self._verify_worker = None
        self._last_report_text = ""
        self._last_report_ok = False
        self._last_report_stamp = ""
        self._last_report_scope = ""
        self._run_categories = list(_CATEGORY_ORDER)
        self._run_started = None
        self._finding_cards: dict = {}
        self.repair_download_progress.connect(
            self._on_download_progress)
        self.repair_download_done.connect(self._on_download_done)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        # P4 (ledger): the Pulse hook's highlight edge rides one
        # page sheet (the finding rows are QFrame#settingsCard;
        # the attribute selector outranks the app rule) instead
        # of a sheet call per highlight plus one per clear.
        self.setStyleSheet(
            "QFrame#settingsCard[highlighted='true'] { border: 2px"
            f" solid {AMBER}; border-radius: 8px; }}")

        # UI Phase 4 (D-P4-28): the S1 truth — the Doctor HAS a
        # sidebar entry now (owner override 2026-10-24, sidebar
        # "Doctor", heartbeat, stack 7), so the page is not a
        # trap and the redundant "← Back to Settings" button is
        # gone. The sidebar is the way back; nothing here
        # re-runs or resets the checks on exit.

        # Status hero — the one Card (§4.3), with the hero number
        # in display type (Orbitron 28px, §3.2): checks passed/total
        # as the hero number. The headline word ("Healthy" /
        # "N issues") stays 20px Sora semibold — the pinned
        # test_rethink_build6 contract — under the number.
        self.hero = Card()
        hero_layout = self.hero.content_layout()
        self.hero_number = QLabel("—")
        self.hero_number.setObjectName("heroNumber")
        font = QFont(first_font_family(DISPLAY_FONT_STACK))
        font.setPointSizeF(TYPE_DISPLAY)
        font.setWeight(QFont.Weight.DemiBold)
        self.hero_number.setFont(font)
        hero_layout.addWidget(self.hero_number)
        self.hero_title = QLabel("Not run yet")
        # Build 6 (§6.6): the headline is the page's one large
        # element — 20 Sora semibold. It is a state, not a display
        # face: Sora, not Orbitron, because it is a sentence
        # fragment the user reads as news.
        self.hero_title.setStyleSheet("font-size: 20px; font-weight: 600;")
        hero_layout.addWidget(self.hero_title)
        self.hero_counts = QLabel(
            "Open this page and VYUK checks herself — no action needed.")
        self.hero_counts.setObjectName("muted")
        self.hero_counts.setWordWrap(True)
        hero_layout.addWidget(self.hero_counts)
        self.hero_last = QLabel("")
        self.hero_last.setTextFormat(Qt.TextFormat.PlainText)
        self.hero_last.setObjectName("muted")
        hero_layout.addWidget(self.hero_last)
        # Phase 18 §6c (D-PC-1): the measured machine profile, in
        # plain words — the one line that says what this PC is and
        # which brain tier it runs. Refreshed when the page opens
        # and after each Doctor run (the measurement may land while
        # the user is elsewhere).
        self.hero_machine = QLabel("")
        self.hero_machine.setTextFormat(Qt.TextFormat.PlainText)
        self.hero_machine.setObjectName("muted")
        self.hero_machine.setWordWrap(True)
        hero_layout.addWidget(self.hero_machine)
        self._refresh_machine_profile()
        self._read_last_run()
        # UI Phase 4 (D-P4-18): run selected checks — six
        # category checkboxes above Run ("Run" runs the
        # selection; "Run all" is the default, all six ticked).
        # The selection persists in doctor/run_selection
        # (QSettings, registered in core/config_spec.py).
        # A grid, not one row: six checkboxes in a row overflow
        # a 640 px window; two rows of three do not — but only
        # with the short Phase 4 labels. The fix-round labels
        # carry a glyph and a count ("✓ Connectivity · 4"), and
        # three of those columns overflow 640 again, so the grid
        # is responsive: three columns at >= 700 px page width,
        # two below (see _relayout_category_grid).
        self._category_boxes: dict = {}
        self._category_base_labels: dict = {}
        self._category_grid = None
        self._category_cols = None
        _cat_counts = _category_check_counts()
        cat_grid = QGridLayout()
        cat_grid.setContentsMargins(0, 6, 0, 0)
        cat_grid.setHorizontalSpacing(12)
        cat_grid.setVerticalSpacing(2)
        self._category_grid = cat_grid
        for _i, _cat in enumerate(_CATEGORY_ORDER):
            # Fix round (F-P4-03, 2026-11-26): each tile carries
            # its count ("Connectivity · 4") — a tile with no
            # number tells the user nothing. The glyph (✓ when
            # ticked) is synced by _sync_category_glyphs, which
            # runs on every toggle and after the stored selection
            # is applied.
            _n = _cat_counts.get(_cat)
            _base = (_CATEGORY_LABELS[_cat] if _n is None else
                     f"{_CATEGORY_LABELS[_cat]} · {_n}")
            self._category_base_labels[_cat] = _base
            _box = QCheckBox(_base)
            _box.setChecked(True)
            _box.toggled.connect(self._on_category_toggled)
            self._category_boxes[_cat] = _box
            cat_grid.addWidget(_box, _i // 3, _i % 3)
        hero_layout.addLayout(cat_grid)
        self._apply_stored_selection()
        self._sync_category_glyphs()
        self._relayout_category_grid()
        row = QHBoxLayout()
        self.btn_run = QPushButton("Run the checks")
        self.btn_run.clicked.connect(self.run)
        row.addWidget(self.btn_run, alignment=Qt.AlignmentFlag.AlignLeft)
        self.btn_run_all = QPushButton("Run all")
        self.btn_run_all.clicked.connect(self._on_run_all)
        row.addWidget(self.btn_run_all,
                      alignment=Qt.AlignmentFlag.AlignLeft)
        self.btn_export = QPushButton("Export report")
        self.btn_export.clicked.connect(self._on_export_clicked)
        row.addWidget(self.btn_export,
                      alignment=Qt.AlignmentFlag.AlignLeft)
        # Phase 18 §6b (installer plan D-DIST-3): user-controlled
        # diagnostics — a preview (version + Doctor summary +
        # ledger excerpt, nothing else) the user approves, then a
        # report FILE under data/diagnostics/ + a ledger entry
        # naming the file. There is no support endpoint to upload
        # to, so the file is the transport (the
        # core/feedback_report.py no-upload precedent).
        self.btn_diagnostics = QPushButton("Send diagnostics")
        self.btn_diagnostics.clicked.connect(
            self._on_send_diagnostics)
        row.addWidget(self.btn_diagnostics,
                      alignment=Qt.AlignmentFlag.AlignLeft)
        self.export_result = QLabel("")
        self.export_result.setTextFormat(Qt.TextFormat.PlainText)
        self.export_result.setObjectName("muted")
        self.export_result.setWordWrap(True)
        hero_layout.addLayout(row)
        hero_layout.addWidget(self.export_result)
        layout.addWidget(self.hero)

        # Wiring Build 3 — Resilience + undo, on this existing
        # page (the Doctor is the diagnostics/status page, so a
        # status surface with fix actions belongs here; no new
        # sidebar entry, no stack renumbering). The status lines
        # come from the existing renderer over the shared gate
        # payload — the same trip signal planner.run_goal halts
        # on — and the two buttons are the actions the audit
        # found missing: a re-arm button for a tripped fence,
        # and an undo button for the last undoable change. Both
        # are confirm-gated (default No); neither enables wake,
        # capture, or voiceprint, and neither runs a tool.
        self.resilience_card = Card(title="Resilience + undo")
        res_layout = self.resilience_card.content_layout()
        self.resilience_label = QLabel(
            "Resilience wiring: not yet configured in this session.")
        self.resilience_label.setObjectName("muted")
        self.resilience_label.setWordWrap(True)
        res_layout.addWidget(self.resilience_label)
        # Look-fix 2 (2026-11-24): the label used to carry the
        # verbatim status lines — a log-dump wall (the libraries
        # list alone is a 100+ char line). The card now shows a
        # short summary from the same payload, and the verbatim
        # lines live behind this disclosure — same facts, one tap
        # away, never hidden.
        self.resilience_details = QLabel("")
        self.resilience_details.setObjectName("muted")
        self.resilience_details.setWordWrap(True)
        self.resilience_details.hide()
        res_layout.addWidget(self.resilience_details)
        self.btn_resilience_details = QPushButton("Show full status")
        self.btn_resilience_details.setCheckable(True)
        self.btn_resilience_details.clicked.connect(
            self._on_resilience_details_toggled)
        res_layout.addWidget(self.btn_resilience_details,
                             alignment=Qt.AlignmentFlag.AlignLeft)
        self._resilience_full_lines: list = []
        # P4 (§5.5): resilience actions are ONE action row, not
        # five stacked buttons.
        res_actions = FlowLayout(spacing=8)
        self.btn_resilience_rearm = QPushButton("Re-arm resilience")
        self.btn_resilience_rearm.clicked.connect(self._on_resilience_rearm)
        res_actions.addWidget(self.btn_resilience_rearm)
        # Code-Perfection Build 1 — "Reset failsafe", same card,
        # no new page, no new sidebar entry. Re-arm alone could
        # never resume control after a failsafe trip; this is the
        # action that clears the failsafe itself, through its own
        # reset path, confirm-gated like re-arm and undo.
        self.btn_failsafe_reset = QPushButton("Reset failsafe")
        self.btn_failsafe_reset.clicked.connect(self._on_failsafe_reset)
        res_actions.addWidget(self.btn_failsafe_reset)
        self.btn_undo_last = QPushButton("Undo last change")
        self.btn_undo_last.clicked.connect(self._on_undo_last)
        res_actions.addWidget(self.btn_undo_last)
        res_layout.addLayout(res_actions)
        # Wave 7 Build 2 — upfront cannot-take-back disclosure,
        # on the same card, no new page, no renumbering. The
        # list is shown BEFORE any change, never after it;
        # a class on it is skipped and listed by undo, never
        # pretended undone.
        self.cannot_undo_label = QLabel(
            "Cannot be taken back: a message sent, a payment "
            "or purchase completed, a post published, a file "
            "deleted with no backup, a system change that "
            "already restarted the machine, an extension "
            "revocation, or a mission journal entry appended.")
        self.cannot_undo_label.setObjectName("muted")
        self.cannot_undo_label.setWordWrap(True)
        res_layout.addWidget(self.cannot_undo_label)
        self.resilience_result = QLabel("")
        self.resilience_result.setTextFormat(Qt.TextFormat.PlainText)
        self.resilience_result.setObjectName("muted")
        self.resilience_result.setWordWrap(True)
        res_layout.addWidget(self.resilience_result)
        layout.addWidget(self.resilience_card)
        self._refresh_resilience_status()

        # Triage Wire Build 3 — developer telemetry posture, on
        # this existing page (the triage row for developer_telemetry_doctor).
        # Report-only: posture_report() opens files read-only and
        # has no writer anywhere in its module, so this button can
        # never edit another product's settings. No new page, no
        # new sidebar entry.
        self.dev_posture_card = Card(title="Developer telemetry posture")
        dev_layout = self.dev_posture_card.content_layout()
        self.dev_posture_label = QLabel(
            "Report-only: VS Code, repo CLI, embedded-platform, "
            "agent, and Cline telemetry posture, as read from "
            "their own settings. Nothing here edits a setting.")
        self.dev_posture_label.setObjectName("muted")
        self.dev_posture_label.setWordWrap(True)
        dev_layout.addWidget(self.dev_posture_label)
        self.btn_dev_posture = QPushButton("Show telemetry posture")
        self.btn_dev_posture.clicked.connect(self._on_dev_posture)
        dev_layout.addWidget(self.btn_dev_posture,
                             alignment=Qt.AlignmentFlag.AlignLeft)
        self.dev_posture_result = QLabel("")
        self.dev_posture_result.setObjectName("muted")
        self.dev_posture_result.setWordWrap(True)
        dev_layout.addWidget(self.dev_posture_result)
        layout.addWidget(self.dev_posture_card)

        # Wave 6 integration — Extensions (harness), on this
        # existing page (Doctor is the diagnostics/status page
        # with fix actions; extensions are a trust/status
        # surface, and a harness with no visible surface would
        # be library-only by another name). No new page, no
        # sidebar entry, no stack renumbering (Doctor stays
        # stack 7). The card calls the SAME shared harness
        # instance as the extension tools (same store), never
        # a second harness or store. Approve / Enable / Revoke
        # each ask HudDialog confirm Yes/No (default No) on top of
        # the harness's own rules; approve never enables, and
        # revoke is terminal. The harness governs extensions;
        # it never loads or runs extension code.
        self.ext_card = Card(title="Extensions (harness)")
        ext_layout = self.ext_card.content_layout()
        self.ext_label = QLabel(
            "No extensions registered yet. Register an extension "
            "with the extension_register tool, then approve and "
            "enable it here or from the palette.")
        self.ext_label.setObjectName("muted")
        self.ext_label.setWordWrap(True)
        ext_layout.addWidget(self.ext_label)
        self.ext_name = QLineEdit()
        self.ext_name.setPlaceholderText("Extension name")
        ext_layout.addWidget(self.ext_name)
        # P4 (§5.5): extension actions are ONE action row.
        ext_actions = FlowLayout(spacing=8)
        self.btn_ext_refresh = QPushButton("Refresh extension status")
        self.btn_ext_refresh.clicked.connect(self._refresh_ext_status)
        ext_actions.addWidget(self.btn_ext_refresh)
        self.btn_ext_approve = QPushButton("Approve")
        self.btn_ext_approve.clicked.connect(self._on_ext_approve)
        ext_actions.addWidget(self.btn_ext_approve)
        self.btn_ext_enable = QPushButton("Enable")
        self.btn_ext_enable.clicked.connect(self._on_ext_enable)
        ext_actions.addWidget(self.btn_ext_enable)
        self.btn_ext_revoke = QPushButton("Revoke")
        self.btn_ext_revoke.clicked.connect(self._on_ext_revoke)
        ext_actions.addWidget(self.btn_ext_revoke)
        ext_layout.addLayout(ext_actions)
        self.ext_result = QLabel("")
        self.ext_result.setObjectName("muted")
        self.ext_result.setWordWrap(True)
        ext_layout.addWidget(self.ext_result)
        layout.addWidget(self.ext_card)
        self._refresh_ext_status()

        # Findings, grouped by severity (failures first).
        # P4 (§5.5): NO scroll-in-scroll — the findings list is a
        # plain widget in the page layout; the page itself scrolls
        # (window_pages_system._build_doctor_page sits in the
        # shell's scroll area). The old nested QScrollArea crushed
        # the list to a 56px slit without its 480px floor.
        self.findings_inner = QWidget()
        self.findings_layout = QVBoxLayout(self.findings_inner)
        self.findings_layout.setContentsMargins(0, 0, 0, 0)
        self.findings_layout.setSpacing(12)
        self.findings_inner.setAutoFillBackground(False)
        layout.addWidget(self.findings_inner, stretch=1)

        # The full report, one disclosure away — "Full report",
        # not a monospace dump as the page.
        self.report_toggle = QPushButton("Full report ▸")
        self.report_toggle.setStyleSheet(
            f"text-align: left; font-weight: 600; color: {TEXT};"
            " background: transparent; border: none; padding: 8px 2px;")
        self.report_toggle.clicked.connect(self._on_report_toggled)
        layout.addWidget(self.report_toggle)
        self.report_view = QTextEdit()
        self.report_view.setAccessibleName("Doctor report")
        self.report_view.setTabChangesFocus(True)
        self.report_view.setReadOnly(True)
        self.report_view.setFontFamily("monospace")
        # QTextEdit keeps its own white base colour (PREMIUM_STYLE
        # has no QTextEdit rule); paint it in the page language
        # explicitly — same BG, text, rim and selection as the app.
        self.report_view.setStyleSheet(
            f"QTextEdit {{ background-color: {BG}; color: {TEXT};"
            f" border: 1px solid {LINE_SUBTLE};"
            f" border-radius: {RADIUS_BTN}px;"
            f" selection-background-color: {SELECTION_BG};"
            f" selection-color: {TEXT}; }}")
        self.report_view.setVisible(False)
        layout.addWidget(self.report_view, stretch=1)

    # ------------------------------------------- run selection
    def _selected_categories(self) -> list:
        """The ticked categories, in _CATEGORY_ORDER."""
        return [c for c in _CATEGORY_ORDER
                if self._category_boxes.get(c) is not None
                and self._category_boxes[c].isChecked()]

    def _apply_stored_selection(self):
        """Tick the boxes from doctor/run_selection ("all" or a
        comma list); a missing or unreadable value reads as all.
        Called once, at build — the boxes own the state after."""
        try:
            settings = getattr(self._window, "settings", None)
            if settings is None:
                return
            stored = str(qsettings_get(
                _RUN_SELECTION_KEY, settings=settings) or "all")
        except Exception:  # noqa: BLE001 — default is all
            return
        if stored.strip().lower() == "all":
            wanted = set(_CATEGORY_ORDER)
        else:
            wanted = {c.strip().lower() for c in stored.split(",")
                      if c.strip()}
        for cat, box in self._category_boxes.items():
            try:
                box.setChecked(cat in wanted)
            except Exception:  # noqa: BLE001 — one box never breaks the rest
                pass

    def _store_selection(self):
        """Persist the ticked categories ("all" when all six are
        ticked, else the comma list) — the next visit, and the
        Pulse Connection row's last-run read, see the same run."""
        try:
            settings = getattr(self._window, "settings", None)
            if settings is None:
                return
            selected = self._selected_categories()
            value = ("all" if len(selected) == len(_CATEGORY_ORDER)
                     else ",".join(selected))
            qsettings_set(_RUN_SELECTION_KEY, value, settings=settings)
        except Exception:  # noqa: BLE001 — persistence is best-effort
            pass

    def _sync_category_glyphs(self):
        """Fix round (F-P4-03): the checked state shows a visible
        check glyph — the global checkbox style paints a checked
        indicator as a solid cyan block with no glyph, so the
        glyph lives in the label: "✓ Connectivity · 4" ticked,
        "Connectivity · 4" unticked. Checked and unchecked are
        distinguishable at a glance, and the count stays visible
        in both states."""
        for cat, box in self._category_boxes.items():
            try:
                _base = self._category_base_labels.get(
                    cat, _CATEGORY_LABELS[cat])
                box.setText(("✓ " if box.isChecked() else "") + _base)
            except Exception:  # noqa: BLE001 — one tile never breaks the rest
                pass

    def _relayout_category_grid(self):
        """Fix round (F-P4-03): the tile grid is responsive —
        three columns at >= 700 px page width, two below. The
        glyph + count labels are wider than the Phase 4 labels,
        and three of them overflow a 640 px window (the hero card
        grew a horizontal scrollbar). A no-op unless the column
        count actually changes, so a resize cannot loop."""
        grid = getattr(self, "_category_grid", None)
        if grid is None or not self._category_boxes:
            return
        cols = 3 if self.width() >= 700 else 2
        if cols == getattr(self, "_category_cols", None):
            return
        self._category_cols = cols
        for i in reversed(range(grid.count())):
            grid.takeAt(i)
        for i, cat in enumerate(_CATEGORY_ORDER):
            grid.addWidget(self._category_boxes[cat],
                           i // cols, i % cols)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout_category_grid()

    def _on_category_toggled(self, _checked=False):
        self._sync_category_glyphs()
        self._store_selection()

    def _on_run_all(self):
        """Tick every category and run — "Run all" is the
        default selection, and this restores it after the user
        unticked some."""
        for box in self._category_boxes.values():
            try:
                box.setChecked(True)
            except Exception:  # noqa: BLE001 — best-effort
                pass
        self._store_selection()
        self.run()

    # ------------------------------------------- Wiring Build 3
    def _resilience_gate(self):
        """The shared gate module, app import path first, test
        path second; configuring it with the app data directory
        is idempotent, so a status refresh never replaces (and
        un-trips) the shared wiring latch."""
        try:
            from voice_assistant.core.gui_facade import resilience_gate as gate  # Phase 3 R1: moved to core/resilience/
        except Exception:  # noqa: BLE001
            from core.gui_facade import resilience_gate as gate  # Phase 3 R1: moved to core/resilience/
        try:
            from voice_assistant.core.gui_facade import DATA_DIR
        except Exception:  # noqa: BLE001
            try:
                from core.gui_facade import DATA_DIR
            except Exception:  # noqa: BLE001
                DATA_DIR = None
        if DATA_DIR is not None:
            try:
                gate.configure_resilience(str(DATA_DIR / "resilience_w3"))
                gate.configure_undo(str(DATA_DIR / "undo_w3.json"))
            except Exception:  # noqa: BLE001 — status still renders
                pass
        # Code-Perfection Build 1: register the undo producers'
        # restorers, so the Undo button below can actually undo
        # a recorded settings change or file write instead of
        # reporting "no restorer registered" for every change.
        try:
            from voice_assistant.core.gui_facade import undo_producers_p1 as _prod
        except Exception:  # noqa: BLE001
            try:
                from core.gui_facade import undo_producers_p1 as _prod
            except Exception:  # noqa: BLE001
                _prod = None
        if _prod is not None:
            try:
                _prod.ensure_producers_registered()
            except Exception:  # noqa: BLE001 — status still renders
                pass
        # Wave 7 Build 2: register the completion restorers
        # too (sandbox files, extension state), so the Undo
        # button below can actually undo those classes
        # instead of reporting "no restorer registered".
        try:
            from voice_assistant.core.gui_facade import undo_completion as _undo7
        except Exception:  # noqa: BLE001
            try:
                from core.gui_facade import undo_completion as _undo7
            except Exception:  # noqa: BLE001
                _undo7 = None
        if _undo7 is not None:
            try:
                _undo7.ensure_undo_completion_registered()
            except Exception:  # noqa: BLE001 — status still renders
                pass
        return gate

    def _shared_harness(self):
        """The shared Wave 6 harness (same store as the tools)."""
        try:
            from voice_assistant.core.gui_facade import integration_harness_tools as _w6
        except Exception:  # noqa: BLE001
            from core.gui_facade import integration_harness_tools as _w6
        return _w6.shared_harness()

    def _refresh_ext_status(self):
        """Render every registered extension's harness status."""
        try:
            harness = self._shared_harness()
            entries = harness.entries
            if not entries:
                self.ext_label.setText("No extensions registered yet.")
                return
            lines = []
            for name in sorted(entries):
                status = harness.status(name)
                status = status if isinstance(status, dict) else {}
                lines.append(
                    f"{name}: {status.get('state', 'unknown')} "
                    f"(licence: {status.get('licence', 'unknown')}; "
                    f"permissions: "
                    f"{', '.join(str(x) for x in status.get('permissions')[:20]) if isinstance(status.get('permissions'), (list, tuple)) else 'none'})")
            self.ext_label.setText("\n".join(lines))
        except Exception:  # noqa: BLE001
            try:
                self.ext_label.setText(
                    "Extensions status unavailable.")
            except Exception:  # noqa: BLE001
                pass

    def _ext_action(self, verb, fn):
        """One harness action behind a Yes/No confirm (default No)."""
        name = self.ext_name.text().strip()
        if not name:
            self.ext_result.setText("Enter an extension name first.")
            return
        try:
            if not HudDialog.confirm(
                self, f"{verb} extension",
                f"{verb} extension {name!r}? "
                + ("Revocation is terminal — it can never be "
                   "re-approved, re-enabled, or re-registered."
                   if verb == "Revoke" else ""),
                destructive=(verb == "Revoke")):
                self.ext_result.setText(f"{verb} cancelled.")
                return
            result = fn(name)
            if not isinstance(result, dict):
                result = {"ok": False, "reason": "unreadable result"}
            if result.get("ok") is True:
                self.ext_result.setText(
                    f"{verb} succeeded: {name} is now "
                    f"{result.get('state', 'unknown')}.")
            else:
                self.ext_result.setText(
                    f"{verb} refused: "
                    f"{result.get('reason') or result.get('errors')}")
        except Exception as exc:  # noqa: BLE001 — report, don't raise
            try:
                self.ext_result.setText(f"{verb} failed. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass
        self._refresh_ext_status()

    def _on_ext_approve(self):
        """Approve button: confirm first, then human approval."""
        # D-05: the harness lookup lives inside the action lambda,
        # so it runs inside _ext_action's try (as _refresh_ext_status
        # already does) — a broken import reports on the card
        # instead of raising out of the button slot.
        self._ext_action(
            "Approve",
            lambda name: self._shared_harness().approve(
                name, approved=True, human=True))

    def _on_ext_enable(self):
        """Enable button: confirm first; refuses unless approved."""
        self._ext_action(
            "Enable",
            lambda name: self._shared_harness().enable(name))

    def _on_ext_revoke(self):
        """Revoke button: confirm first; revocation is terminal."""
        self._ext_action(
            "Revoke",
            lambda name: self._shared_harness().revoke(
                name, reason="revoked from Doctor page"))

    def _refresh_resilience_status(self):
        """Render the shared gate payload through the existing
        renderer. Never raises: a broken status surface must not
        break the Doctor page.

        Look-fix 2 (2026-11-24): the card shows a short summary
        derived from the structured payload (never invented), and
        the verbatim lines live behind "Show full status" — the
        wall of log lines is gone, the facts are one tap away.
        """
        try:
            gate = self._resilience_gate()
            lines = gate.render_status_lines()
            self._resilience_full_lines = list(lines or [])
            try:
                status = gate.resilience_status()
            except Exception:  # noqa: BLE001 — fall back to the lines
                status = None
            self.resilience_label.setText(
                self._resilience_summary(status, lines))
            self._sync_resilience_details()
        except Exception:  # noqa: BLE001
            try:
                self.resilience_label.setText(
                    "Resilience wiring: status unavailable.")
                self._resilience_full_lines = []
                self._sync_resilience_details()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _resilience_summary(status, lines):
        """Short human summary of the gate payload.

        The summary names the state (healthy / tripped / not
        configured), safe mode, and the counts — the library names,
        fence wordings and pilot-only items stay in the verbatim
        lines behind the disclosure, so nothing is lost. When the
        structured payload is unavailable, the summary IS the
        verbatim lines (the old behaviour), never a guess.
        """
        if not isinstance(status, dict):
            if isinstance(lines, (list, tuple)):
                return "\n".join(str(line) for line in lines[:50])
            return str(lines or "")
        if status.get("configured") is not True:
            summary = ["Resilience wiring: not yet configured in this session."]
            if status.get("tripped") is True:
                summary.append("Control is paused: "
                               + (status.get("trip_reason")
                                  or "failsafe tripped"))
            return "\n".join(summary)
        if status.get("tripped") is True:
            summary = ["Resilience wiring: TRIPPED — "
                       + (status.get("trip_reason")
                          or "failsafe tripped")]
        else:
            summary = ["Resilience wiring: healthy"]
        summary.append("Safe mode: "
                       + ("engaged" if status.get("safe_mode") is True
                          else "not engaged"))
        fences = status.get("fences")
        fences = fences if isinstance(fences, (list, tuple)) else []
        # Fix round (F-04, parent wording 2026-11-26): the summary
        # card speaks in plain words — the numbers stay live.
        summary.append(f"Safety guards on: {len(fences)}")
        libraries = status.get("libraries")
        libraries = libraries if isinstance(libraries, (list, tuple)) else []
        summary.append(f"Libraries protected: {len(libraries)}")
        owed = status.get("owed_reads")
        owed = owed if isinstance(owed, dict) else {}
        if owed:
            summary.append(
                f"Licence checks waiting on you: {len(owed)}")
        proof = status.get("field_proof")
        if isinstance(proof, str) and proof.strip():
            summary.append(" ".join(proof.split())[:300])
        return "\n".join(summary)

    def _sync_resilience_details(self):
        """Show or hide the verbatim lines behind the disclosure."""
        try:
            show = bool(
                getattr(self.btn_resilience_details, "isChecked", lambda: False)())
            self.resilience_details.setVisible(show)
            if show:
                self.resilience_details.setText(
                    "\n".join(self._resilience_full_lines)
                    or "No further status lines.")
            self.btn_resilience_details.setText(
                "Hide full status" if show else "Show full status")
        except Exception:  # noqa: BLE001 — the toggle never breaks the page
            pass

    def _on_resilience_details_toggled(self):
        """The disclosure toggle — re-sync the details label."""
        self._sync_resilience_details()

    def _on_resilience_rearm(self):
        """Re-arm button: confirm first (default No), then the
        gate's human + approved re-arm. The result says plainly
        whether control actually resumed or the failsafe still
        holds it paused — re-arming the wiring never claims to
        clear the failsafe."""
        try:
            if not HudDialog.confirm(
                self, "Re-arm resilience",
                "Re-arming resumes control after a trip. "
                "Only re-arm if you know why it tripped."):
                self.resilience_result.setText("Re-arm cancelled.")
                return
            gate = self._resilience_gate()
            result = gate.rearm_resilience(approved=True, human=True)
            if not isinstance(result, dict):
                result = {"rearmed": False, "reason": "unreadable result"}
            if result.get("rearmed") is True:
                if result.get("failsafe_still_tripped") is True:
                    self.resilience_result.setText(
                        "Re-armed, but the failsafe is still tripped — "
                        "control stays paused until the failsafe is reset.")
                else:
                    self.resilience_result.setText(
                        "Resilience re-armed — control resumed.")
            else:
                self.resilience_result.setText(
                    f"Re-arm refused: {result.get('reason', 'unknown')}")
        except Exception as exc:  # noqa: BLE001 — report, don't raise
            try:
                self.resilience_result.setText(f"Re-arm failed. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass
        self._refresh_resilience_status()

    def _on_failsafe_reset(self):
        """Reset failsafe button: confirm first (default No),
        then the gate's reset through the failsafe module's own
        reset path. The result names each source separately: a
        reset that leaves the wiring latch tripped still pauses
        control, and only re-arm plus reset together resume it."""
        try:
            if not HudDialog.confirm(
                self, "Reset failsafe",
                "Reset the failsafe watchdog? Only reset if you "
                "know why it tripped."):
                self.resilience_result.setText("Failsafe reset cancelled.")
                return
            gate = self._resilience_gate()
            result = gate.reset_failsafe(approved=True, human=True)
            if not isinstance(result, dict):
                result = {"reset": False, "reason": "unreadable result"}
            if result.get("reset") is True:
                if result.get("wiring_still_tripped") is True:
                    self.resilience_result.setText(
                        "Failsafe reset, but the wiring latch is still "
                        "tripped — control stays paused until re-arm.")
                else:
                    self.resilience_result.setText(
                        "Failsafe reset — control resumed.")
            else:
                self.resilience_result.setText(
                    f"Failsafe reset refused: "
                    f"{result.get('reason', 'unknown')}")
        except Exception as exc:  # noqa: BLE001 — report, don't raise
            try:
                self.resilience_result.setText(
                    f"Failsafe reset failed. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass
        self._refresh_resilience_status()

    def _on_undo_last(self):
        """Undo button: confirm first (default No), then the
        gate's undo of the last undoable recorded change. A
        non-undoable latest change, a missing restorer, or a
        tripped failsafe is reported honestly, never as undone."""
        try:
            if not HudDialog.confirm(
                self, "Undo last change",
                "Undo the last change that can be taken back? "
                "Changes that cannot be taken back are left alone."):
                self.resilience_result.setText("Undo cancelled.")
                return
            gate = self._resilience_gate()
            result = gate.undo_last(approved=True)
            if not isinstance(result, dict):
                result = {"undone": False, "reason": "unreadable result"}
            if not isinstance(result, dict):
                result = {"undone": False, "reason": "unreadable result"}
            skipped = result.get("skipped_non_undoable")
            skipped = skipped if isinstance(skipped, (list, tuple)) else []
            note = ""
            if skipped:
                note = (" (skipped changes that cannot be taken back: "
                        + ", ".join(str(s.get("id", "?")) if isinstance(s, dict) else "?" for s in skipped[:20])
                        + ")")
            if result.get("undone") is True:
                self.resilience_result.setText(
                    f"Undone: {result.get('id')} "
                    f"({result.get('class')}).{note}")
            else:
                self.resilience_result.setText(
                    f"Nothing undone: {result.get('reason', 'unknown')}"
                    f"{note}")
        except Exception as exc:  # noqa: BLE001 — report, don't raise
            try:
                self.resilience_result.setText(f"Undo failed. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass
        self._refresh_resilience_status()

    def _on_dev_posture(self):
        """Telemetry posture button: report-only, never edits.

        Calls developer_telemetry_doctor.posture_report() against the real
        home directory and renders its verdicts as text. The
        leaf module contains no writer, so nothing here can
        change another product's settings; a missing file
        reports as unknown/absent, never as an invented state.
        """
        try:
            from voice_assistant.core.gui_facade import developer_telemetry_doctor as _doctor

            report = _doctor.posture_report(os.path.expanduser("~"))
            gh = report.get("gh", {})
            pio = report.get("platformio", {})
            aider = report.get("aider_analytics", {})
            lines = [
                "VS Code telemetryLevel: %s"
                % (report.get("vscode_telemetryLevel"),),
                "Repo CLI forced off: %s"
                % (gh.get("forced_off"),),
                "Embedded-platform forced off: %s"
                % (pio.get("env_forced_off"),),
                "Agent analytics persisted: %s (%s)"
                % (aider.get("persisted"), aider.get("state")),
                "Cline capture checklist items: %d (report only)"
                % (len(report.get("cline_capture_checklist", [])),),
            ]
            self.dev_posture_result.setText("\n".join(lines))
        except Exception as exc:  # noqa: BLE001 — report, don't raise
            try:
                self.dev_posture_result.setText(
                    f"Posture report unavailable. {plain_error_text(exc)}")
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ run
    def _read_last_run(self):
        try:
            settings = getattr(self._window, "settings", None)
            if settings is not None:
                last = " ".join(str(qsettings_get(
                    "doctor/last_run", settings=settings)
                    or "").split())[:120]
                if last:
                    self.hero_last.setText(f"Last run: {last}")
        except Exception:  # noqa: BLE001
            pass

    def _refresh_machine_profile(self):
        """Phase 18 §6c (D-PC-1): the hero's machine line, from
        data/machine_profile.json. The profile is measured on
        first run (onboarding, worker thread); when it is absent
        the line says so plainly instead of guessing. Never
        raises — a missing profile is a line, not an error."""
        try:
            from voice_assistant.core.gui_facade import (
                machine_profile_sentence, read_machine_profile)

            self.hero_machine.setText(machine_profile_sentence(
                read_machine_profile()))
        except Exception:  # noqa: BLE001 — the line stays empty
            pass

    def ensure_initial_run(self):
        """First visit runs the checks; later visits show the last
        result until Run again is pressed (idempotent)."""
        if not self._ran:
            self.run()

    def run(self):
        # v5.57.1 (item 1): the worker reference goes stale. The
        # finished signal is wired to deleteLater, so once Qt has
        # processed the deletion the stored wrapper's C++ object
        # is gone — and calling isRunning() on it raises
        # RuntimeError (libshiboken: Internal C++ object already
        # deleted), which Qt swallows inside the slot, so a later
        # Run-again click visibly does NOTHING (proven by a
        # micro-probe in this exact Qt build; the earlier
        # full-page probe missed it by racing the deletion —
        # it clicked milliseconds after completion, before the
        # DeferredDelete was processed, while a real user clicks
        # minutes later, after it). A dead reference reads as
        # "not running" here, and _on_done clears the reference
        # outright — the same pattern the briefing worker already
        # follows (window_shell.py clears _briefing_worker in its
        # done handler).
        if self._worker is not None:
            try:
                if self._worker.isRunning():
                    return
            except RuntimeError:  # noqa: BLE001 — stale worker
                self._worker = None
        # UI Phase 4 (D-P4-18): "Run" runs the selection — with
        # nothing ticked there is nothing to run, and the hero
        # says so instead of running everything behind the
        # user's back.
        categories = self._selected_categories()
        if not categories:
            self.hero_title.setText("Nothing selected")
            self.hero_title.setStyleSheet(
                "font-size: 20px; font-weight: 600;")
            self.hero_counts.setText(
                "Tick at least one category above, or press "
                "Run all.")
            return
        self._store_selection()
        self._ran = True
        # UI Phase 4 (D-P4-19): the run's duration, measured
        # from here to _on_done.
        self._run_started = time.monotonic()
        self._run_categories = list(categories)
        self.btn_run.setEnabled(False)
        self.btn_run.setText("Running…")
        self.hero_title.setText("Checking…")
        self.hero_title.setStyleSheet("font-size: 20px; font-weight: 600;")
        self.hero_counts.setText(
            "VYUK is running her checks. This takes a few seconds.")
        worker = _DoctorWorker(self, categories=categories)
        worker.done.connect(self._on_done)
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        worker.start()

    def stop_checks(self):
        """Stop a running checks worker and wait until its thread
        is finished. Field-check fix #3 (U7): closing the window
        while the worker runs used to abort the process — Qt
        destroys a QThread still running with SIGABRT — so the
        window's closeEvent calls this first, before any teardown
        touches the page. Idempotent and never raises: a missing
        or already-finished worker is a no-op, and a stale
        reference (C++ object already deleted) reads as not
        running. The bounded wait covers the normal stop (the
        child process is killed, so communicate() returns at
        once); terminate() is only the last resort for a worker
        stuck inside one hanging in-process check — at close
        nothing reads its result afterwards, and terminating it
        beats the guaranteed abort of destroying it running."""
        worker = self._worker
        if worker is None:
            return
        try:
            if not worker.isRunning():
                self._worker = None
                return
        except RuntimeError:  # noqa: BLE001 — stale worker
            self._worker = None
            return
        try:
            worker.stop()
        except Exception:  # noqa: BLE001 — stop must never raise
            pass
        try:
            worker.wait(5000)
        except Exception:  # noqa: BLE001 — wait must never raise
            pass
        try:
            if worker.isRunning():
                worker.terminate()
                worker.wait(1000)
        except Exception:  # noqa: BLE001 — last resort, never raise
            pass
        self._worker = None

    def _on_done(self, payload: dict):
        # D-07: a malformed worker payload never leaves the hero
        # stuck on "Checking…" — a non-dict payload reads as a
        # failed run with its own honest line.
        if not isinstance(payload, dict):
            payload = {"ok": False,
                       "error": "the Doctor run returned a "
                                "malformed result"}
        # v5.57.1 (item 1): clear the worker reference the moment
        # the run is done — finished→deleteLater will delete the
        # C++ object, and run() must never touch the stale
        # wrapper again (see run()).
        self._worker = None
        self.btn_run.setEnabled(True)
        self.btn_run.setText("Run again")
        self._clear_findings()
        _cats = [c for c in getattr(self, "_run_categories", [])
                 if c in _CATEGORY_ORDER]
        _partial = 0 < len(_cats) < len(_CATEGORY_ORDER)
        _scope = ("selected categories only: " + ", ".join(
            _CATEGORY_LABELS[c] for c in _cats)) if _partial else ""
        if payload.get("ok") is not True:
            self.hero_number.setText("—")
            self.hero_title.setText("Doctor couldn't run")
            self.hero_title.setStyleSheet(
                "font-size: 20px; font-weight: 600; color: %s;" % _BROKEN)
            err = plain_display_text(
                str(payload.get("error", "")))
            self.hero_counts.setText(
                f"Doctor could not finish. {err} "
                "Press Run again to retry.")
            if payload.get("text"):
                self.report_view.setPlainText(str(payload["text"]))
                self._last_report_text = str(payload["text"])
                self._last_report_ok = False
                self._last_report_scope = _scope
                self._last_report_stamp = (
                    datetime.datetime.now().strftime(
                        "%d %b %Y, %H:%M:%S"))
            else:
                self._last_report_text = ""
                self._last_report_ok = False
                self._last_report_scope = _scope
                self._last_report_stamp = ""
                self.report_view.setPlainText(
                    "Doctor could not finish. " + err
                    + " Press Run again to retry.")
            return
        # Fix round (F-P4-02, parent ruling 2026-11-26): the hero
        # counts CHECKS — one outcome per check, the worst verdict
        # that check produced — so the three numbers sum to the
        # number of checks run (40 for a full run). The worker
        # carries them as "check_counts"; a payload without them
        # (an old cached result) falls back to the verdict counts.
        _hero = (payload.get("check_counts")
                 or payload.get("counts") or {})
        if not isinstance(_hero, dict):
            _hero = {}

        def _n(value):
            if isinstance(value, bool) or not isinstance(value, int):
                return 0
            return max(0, value)
        n_pass = _n(_hero.get("PASS"))
        n_warn = _n(_hero.get("WARN"))
        n_fail = _n(_hero.get("FAIL"))
        _counts = payload.get("counts")
        if isinstance(_counts, dict):
            if payload.get("check_counts"):
                n_pass = min(n_pass, _n(_counts.get("PASS")))
        findings = payload.get("findings")
        if not isinstance(findings, list):
            findings = []
        findings = [f for f in findings
                    if isinstance(f, dict)
                    and f.get("status") in ("WARN", "FAIL")]
        n_warn = max(n_warn, sum(
            1 for f in findings if f["status"] == "WARN"))
        n_fail = max(n_fail, sum(
            1 for f in findings if f["status"] == "FAIL"))
        _total = n_pass + n_warn + n_fail
        if not _total or not str(payload.get("text") or "").strip():
            self._on_done({"ok": False,
                           "error": "the checks produced no "
                                    "verdicts, so nothing was "
                                    "actually checked",
                           "text": str(payload.get("text") or "")})
            return
        self.hero_number.setText(f"{n_pass}/{_total} checks")
        self.hero_counts.setText(
            f"{n_pass} checks passed · {n_warn} warnings · "
            f"{n_fail} failures"
            + (f" — {_scope}; the other categories did not run."
               if _partial else ""))
        n_issues = n_warn + n_fail
        if n_issues:
            self.hero_title.setText(
                f"{n_issues} issues"
                + (" in the selected categories" if _partial
                   else ""))
            color = _BROKEN if n_fail else _ATTENTION
        else:
            self.hero_title.setText(
                "Healthy in the selected categories" if _partial
                else "Healthy")
            color = _HEALTHY
        self.hero_title.setStyleSheet(
            "font-size: 20px; font-weight: 600; color: %s;" % color)
        # UI Phase 4 (D-P4-19): the hero stamp carries the year,
        # the seconds, and the run duration — stored in the SAME
        # doctor/last_run key (no third QSettings key), displayed
        # verbatim. The Pulse Connection row strips the
        # " (took …)" suffix when it reads the same key.
        _took = ""
        if self._run_started is not None:
            _secs = max(0, int(round(
                time.monotonic() - self._run_started)))
            _took = f" (took {_secs} s)"
        self._run_started = None
        now = datetime.datetime.now().strftime("%d %b %Y, %H:%M:%S")
        stamp = f"{now}{_took}"
        try:
            settings = getattr(self._window, "settings", None)
            if settings is not None:
                qsettings_set("doctor/last_run", stamp, settings=settings)
        except Exception:  # noqa: BLE001
            pass
        self.hero_last.setText(
            f"Last run: {stamp}"
            + (f" ({_scope})" if _partial else ""))
        self._refresh_machine_profile()
        self._last_report_text = str(payload.get("text") or "")
        self._last_report_ok = True
        self._last_report_scope = _scope
        self._last_report_stamp = stamp
        # M-58 confirm popup (click-anywhere Batch 0, Plan 9 §7.2):
        # the write proof asks him to confirm the RESULT in the
        # dialog — this runs on the GUI thread (_on_done is a slot),
        # after the proof ran in the worker. His answer is written
        # onto the finding's card, next to the receipt the proof
        # recorded. A dialog failure is a No, as before.
        for finding in findings:
            if str(finding.get("label", "")).strip() != "Write proof":
                continue
            try:
                confirmed = HudDialog.confirm(
                    self, "Write proof",
                    "%s\n\nConfirm this result?"
                    % str(finding.get("detail", "") or ""))
            except Exception:  # noqa: BLE001 — no dialog: No
                confirmed = False
            finding["detail"] = (
                "%s — You confirmed: %s."
                % (str(finding.get("detail", "") or "").rstrip(),
                   "yes" if confirmed else "no"))
            break
        self._finding_cards = {}
        if not findings:
            # P4: the all-clear state is a Card, not a bare frame.
            card = Card()
            if n_warn or n_fail:
                _msg = ("The counts above report issues, but no "
                        "finding cards came back — see the full "
                        "report below.")
            elif _partial:
                _msg = ("No findings — every selected check "
                        "passed. The other categories did not run.")
            else:
                _msg = "No findings — every check passed."
            ok = QLabel(_msg)
            ok.setObjectName("muted")
            ok.setWordWrap(True)
            card.content_layout().addWidget(ok)
            self.findings_layout.addWidget(card)
        else:
            for group, wanted in (("FAILURES", "FAIL"),
                                  ("WARNINGS", "WARN")):
                group_findings = [f for f in findings
                                  if f["status"] == wanted]
                if not group_findings:
                    continue
                kicker = QLabel(group)
                font = QFont()
                font.setPointSizeF(TYPE_SECTION)
                font.setWeight(QFont.Weight.DemiBold)
                kicker.setFont(font)
                # P4 (ledger): size rides QFont and the colour the
                # palette (no QSS rule matches this bare label, so
                # the palette ink is what paints) — no sheet call.
                _pal = kicker.palette()
                _pal.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
                kicker.setPalette(_pal)
                self.findings_layout.addWidget(kicker)
                # UI Phase 4 (D-P4-17): group by category inside
                # severity, in _CATEGORY_ORDER, with a category
                # kicker. A finding whose marker is missing (an
                # old cached report) lands under OTHER, last —
                # never silently dropped, never mis-grouped.
                for cat in list(_CATEGORY_ORDER) + [""]:
                    if cat:
                        cat_findings = [
                            f for f in group_findings
                            if f.get("category") == cat]
                    else:
                        cat_findings = [
                            f for f in group_findings
                            if f.get("category")
                            not in _CATEGORY_ORDER]
                    if not cat_findings:
                        continue
                    cat_kicker = QLabel(cat.upper() if cat else "OTHER")
                    cat_kicker.setStyleSheet(
                        f"font-size: {TYPE_SECTION}px; font-weight: 600;"
                        f" color: {TEXT};")
                    self.findings_layout.addWidget(cat_kicker)
                    for finding in cat_findings:
                        card = self._finding_row(finding)
                        self._finding_cards[
                            str(finding.get("label", ""))] = card
                        self.findings_layout.addWidget(card)
        self.findings_layout.addStretch()
        self.report_view.setPlainText(
            str(payload.get("text") or ""))

    # ------------------------------------------------------------ cards
    def _clear_findings(self):
        while self.findings_layout.count():
            item = self.findings_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    # ------------------------------------------------------------ repairs
    # UI Phase 4 (D-P4-16): the pack findings whose repair is the
    # background download — only when the detail says the pack
    # is NOT there yet. A partial pack ("downloads resume where
    # they left off") is already downloading; starting another
    # would be a second downloader, which the brief forbids.
    _PACK_DOWNLOAD_LABELS = (
        "Offline pack", "STT tier (Whisper)", "Local vision (VLM)",
        "Voice (Kokoro)", "Fallback voice (Piper)")
    _PACK_DOWNLOAD_PHRASES = (
        "not downloaded yet", "isn't downloaded yet",
        "isn't provisioned yet")

    def _pip_repair_specs(self):
        """doctor.py's allowlist (R-P4-A) — the single source of
        truth; a missing import reads as no repair, never as an
        open pip install."""
        try:
            from voice_assistant import doctor as _doctor
        except ImportError:  # running un-packaged, next to doctor.py
            try:
                import doctor as _doctor
            except ImportError:  # D-04: a missing import reads as
                return {}  # no repair, never a crash out of _repair_for.
        return dict(getattr(_doctor, "_PIP_REPAIR_SPECS", {}) or {})

    def _repair_for(self, finding: dict):
        """The safe repair for one finding, or None (no safe
        repair — the card says so with the reason). The ruled
        table (D-P4-16); anything outside it is None, and a pip
        repair only ever names a package in the allowlist."""
        label = str(finding.get("label", ""))
        status = str(finding.get("status", ""))
        detail = str(finding.get("detail", ""))
        if status not in ("WARN", "FAIL"):
            return None
        # Missing dependency — pip install the named requirement,
        # bounded to the declared set (R-P4-A). Required deps
        # FAIL; optional ones WARN and the repair is offered as
        # optional (the verb says so).
        if (label.startswith("Dependency: ")
                or label.startswith("Local brain dependency: ")):
            import_name = label.split(": ", 1)[1].strip()
            spec = self._pip_repair_specs().get(import_name)
            if spec is None:
                return None
            if getattr(sys, "frozen", False):
                # D-06: the frozen exe has no pip — sys.executable
                # is VYUK.exe, so the repair button would always
                # fail. No repair is offered; _no_repair_reason
                # says so (see the Dependency branch there).
                return None
            optional = status == "WARN"
            return {
                "kind": "pip",
                "verb": (f"Install {import_name} (optional)"
                         if optional else f"Install {import_name}"),
                "spec": spec, "import_name": import_name,
                "scope": (f"Installs {spec} into this Python "
                          "environment with pip. Nothing else "
                          "changes; no other package is touched."),
                "verify_check": ("check_deps"
                                 if label.startswith("Dependency: ")
                                 else "check_brain"),
                "verify_label": label,
            }
        # Unwritable data dir — D-06: dropped, no automatic
        # repair. The old chmod repair (os.chmod 0o755) reported
        # success but changes no Windows ACL, so a
        # permission-denied data dir was reported fixed when it
        # was not. No real ACL repair exists in the tree (the only
        # icacls mention is a denylisted command in
        # core/desktop/control_shell.py), so there is no repair to
        # offer — _no_repair_reason says to fix the folder by hand.
        if label == "Data directory":
            return None
        # Missing model/voice pack — the existing background
        # download (the same path Connect uses), never a second
        # downloader.
        if label in self._PACK_DOWNLOAD_LABELS and any(
                p in detail for p in self._PACK_DOWNLOAD_PHRASES):
            return {
                "kind": "download",
                "verb": "Download the pack",
                "scope": ("Starts the same background download "
                          "Connect uses (ears, then voice, then "
                          "brain). It resumes from partial files "
                          "if it was interrupted; nothing is "
                          "downloaded twice."),
                "verify_check": ("check_piper_voice"
                                 if label == "Fallback voice (Piper)"
                                 else "check_brain"),
                "verify_label": label,
            }
        # Corrupt receipt store — back it up and let VYUK
        # recreate it. Destructive (the store is removed), so
        # the confirm is typed, and it carries the
        # unknown-outcome warning.
        if label == "Tool receipt store" and status == "FAIL":
            return {
                "kind": "receipt",
                "verb": "Back up + recreate the store",
                "scope": ("Backs the corrupt store up beside itself "
                          "and removes it, so VYUK recreates an "
                          "empty store on the next tool call."),
                "warning": ("Recreating loses the unknown-outcome "
                            "guard history — check no interrupted "
                            "tool call is still outstanding first. "
                            "The backup keeps the corrupt file for "
                            "inspection."),
                "verify_check": "check_receipt_store",
                "verify_label": label,
            }
        # Stale .env / unsaved brain — navigation IS the repair
        # (D-P4-16): the card keeps its "Open How VYUK thinks"
        # button, and no separate Repair button appears.
        if label == "Stored brain":
            return {"kind": "nav"}
        return None

    # Reasons a finding has no automatic repair (D-P4-16): the
    # card shows "No automatic repair — this one needs you"
    # with the reason. Exact label first, then the longest
    # matching prefix, then the generic fallback.
    _NO_REPAIR_REASONS = {
        "Brain": "needs your key or your Ollama install — a repair never touches credentials or installs a server.",
        "API key": "needs your key — a repair never touches credentials.",
        "Cloud doors (REST + Live)": "needs a network or account look — nothing on this machine to install or fix.",
        "Gemini key tier": "lives in your Google AI Studio project's billing — VYUK can't read it from here.",
        "Data directory": "the folder permissions need a manual Windows ACL fix (right-click the folder → Properties → Security) — there is no automatic repair: os.chmod changes no Windows ACL.",
        "Tool receipt store": "the store is missing, not corrupt — run a tool once and it comes back on its own.",
        "Write proof": "the proof ran and the write failed — fix the cause (see Data directory) and re-run.",
        "Your world": "needs you to connect Google in Settings — a repair can't sign you in.",
        "Watchers": "the watcher code itself needs a look — open core/watchers.py.",
        "Syntax check": "a code error — open the file the check names and fix it.",
        "Tool registry": "a registration failed — the code needs a look, not a reinstall.",
        "Control pack": "a pack is missing tools — the code needs a look.",
        "Tool count": "a registration block didn't run — the code needs a look.",
        "Module imports": "already reported under Dependency — fix that line first.",
        "Pack registrations": "a pack failed to register — the code needs a look.",
        "Microphone": "needs a microphone connected or enabled in the OS sound settings.",
        "Microphone drops": "close other apps using the microphone, or pick a different one in Settings.",
        "Microphone (deep check)": "needs a finished session to measure against.",
        "Adaptive VAD floor": "needs a live session — the floor is estimated while VYUK listens.",
        "Install-tree integrity": "the tree disagrees with the signed manifest — repair from the pristine source instead of an automatic fix.",
        "GUI assets": "shipped files are missing — repair from the pristine source on the Distribution & repair card below.",
        "Secrets at rest": "needs a protection backend on this machine — installing one is a system change, not a VYUK repair.",
        "Presence": "the auto-start state couldn't be read — nothing safe to change automatically.",
        "Failure clusters": "diagnostics only — a cluster is a report, not something to fix.",
        "Learning": "the extractor code needs a look.",
        "Platform backend": "the platform backend is an environment choice, not a repair.",
        "MCP server": "fix the entry in mcp_servers.json.",
        "MCP toolbox servers": "fix mcp_servers.json; the built-in defaults still apply.",
        "Home Assistant": "configure the instance in Settings — a repair can't reach your home server.",
        "OCR engine": "the Tesseract binary arrives with the installer — a repair can't fetch a system binary.",
        "Real Chrome (CDP)": "needs Chrome running with remote debugging — start it and re-run.",
        "Capability probes": "diagnostics only — the probes report, they don't fix.",
        "Tool payload": "the offered set is over budget — shrink DESKTOP_TOOL_PRIORITY first.",
        "Tool router": "the routed set is wrong — the code needs a look.",
        "VYUK memory": "the tier couldn't be resolved — the code needs a look.",
        "VYUK process load": "the load reading came back unusable — reinstall psutil (see Dependency) or ignore it.",
        "Activity log": "the log rotates itself — nothing to fix.",
        "Folder name": "renaming the folder VYUK runs from can't be done while she's running.",
        "Python version": "needs a newer Python installed — a system change, not a VYUK repair.",
        "Lite session": "the lite client must import cleanly — the code needs a look.",
        "Doctor check": "the check itself is broken — a repair can't verify against a broken check.",
        "Tool state files": "the packs recreate these on next use.",
    }

    def _no_repair_reason(self, finding: dict) -> str:
        label = str(finding.get("label", ""))
        detail = str(finding.get("detail", ""))
        # A fix naming a package outside the declared set (R-P4-A).
        if (label.startswith("Dependency: ")
                or label.startswith("Local brain dependency: ")):
            if getattr(sys, "frozen", False):
                # D-06: in the frozen app the repair is refused
                # for a different reason — no pip — and only when
                # the package IS in the declared set.
                import_name = label.split(": ", 1)[1].strip()
                if self._pip_repair_specs().get(import_name) is not None:
                    return ("the frozen app has no pip to install "
                            "it with — this one needs the next "
                            "installer build, or a dev checkout.")
            return ("the fix names a package outside VYUK's declared "
                    "dependency set — a repair never installs an "
                    "undeclared package.")
        # A Watchers WARN that is really the missing psutil.
        if label == "Watchers" and "psutil is not installed" in detail:
            return ("install psutil — see the Dependency: psutil "
                    "finding above.")
        if label in self._NO_REPAIR_REASONS:
            return self._NO_REPAIR_REASONS[label]
        best = ""
        for key, reason in self._NO_REPAIR_REASONS.items():
            if (label.startswith(key)
                    and (len(label) == len(key)
                         or not label[len(key)].isalnum())
                    and len(key) > len(best)):
                best = key
        if best:
            return self._NO_REPAIR_REASONS[best]
        return ("no safe automatic repair exists for this finding — "
                "it needs a person to look at the fix text.")

    def _next_step(self, label: str):
        """A navigation button for findings that name a place VYUK
        can open, or None — the fix text (when present) is the step
        for everything else. Pack/download first: it is the most
        specific match, ahead of the broader brain/key match."""
        low = label.lower()
        if "pack" in low or "download" in low:
            return ("Download her on-PC brain",
                    lambda: self._window._setup_local_brain())
        if "brain" in low or "key" in low:
            return ("Open How VYUK thinks",
                    lambda: self._window.show_settings_card(
                        "How VYUK thinks"))
        if "voice" in low or "piper" in low:
            return ("Open Voice",
                    lambda: self._window.show_settings_card("Voice"))
        if "mic" in low or "audio" in low:
            return ("Open Microphone",
                    lambda: self._window.show_settings_card(
                        "Microphone"))
        return None

    def _finding_row(self, finding: dict) -> QFrame:
        """One issue as a row (Build 6 §6.6): title + detail + next
        step on the left, the fix action on the right. The grouped
        kickers above still say which rows are failures.

        UI Phase 4 (D-P4-16/D-P4-27): the repair action (or the
        honest "no automatic repair") and the W10 links live
        under the fix text — never beside it at narrow widths
        (§6.1: the repair button sits below the fix text under
        640 px; under the text it is below it at every width).
        The result label under the repair button carries the
        progress, the evidence, and the re-check verdict."""
        row = QFrame()
        row.setObjectName("settingsCard")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(12, 8, 12, 8)
        row_layout.setSpacing(12)
        # P4 (§5.5, A16j): severity gets a visual language —
        # colour + icon + headline + fix, not 13px semibold text
        # alone. The row stays a QFrame "settingsCard" with a
        # QHBoxLayout (the pinned test_findings_are_rows_not_cards
        # contract); the language is a 3px accent bar + a 20px
        # Phosphor severity icon at the row's left.
        _sev = str(finding.get("status", ""))
        _sev_color = DANGER if _sev == "FAIL" else AMBER
        _sev_icon = "x" if _sev == "FAIL" else "cloud-lightning"
        _bar = QLabel()
        _bar.setFixedWidth(3)
        # P4 (ledger): the 3px bar's colour rides the palette
        # (auto-fill paints the Window role) — no sheet call.
        _bar.setAutoFillBackground(True)
        _bar_pal = _bar.palette()
        _bar_pal.setColor(QPalette.ColorRole.Window, QColor(_sev_color))
        _bar.setPalette(_bar_pal)
        row_layout.addWidget(_bar)
        _icon = QLabel()
        try:
            _icon.setPixmap(make_icon(
                _sev_icon, color=_sev_color,
                size=20).pixmap(20, 20))
        except Exception:  # noqa: BLE001 — icon never breaks a row
            _icon.setVisible(False)
        _icon.setAlignment(Qt.AlignmentFlag.AlignTop)
        row_layout.addWidget(_icon)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(2)
        title = QLabel(str(finding.get("label") or "Finding"))
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setStyleSheet("font-size: 13px; font-weight: 600;")
        title.setWordWrap(True)
        left.addWidget(title)
        if finding.get("detail"):
            detail = QLabel(str(finding["detail"]))
            detail.setTextFormat(Qt.TextFormat.PlainText)
            detail.setObjectName("muted")
            detail.setWordWrap(True)
            left.addWidget(detail)
        if finding.get("fix"):
            step = QLabel(f"Next step: {finding['fix']}")
            step.setTextFormat(Qt.TextFormat.PlainText)
            step.setWordWrap(True)
            left.addWidget(step)
        repair = self._repair_for(finding)
        result_label = QLabel("")
        result_label.setTextFormat(Qt.TextFormat.PlainText)
        result_label.setObjectName("muted")
        result_label.setWordWrap(True)
        result_label.hide()
        if repair is not None and repair.get("kind") != "nav":
            repair_btn = QPushButton(repair["verb"])
            repair_btn.clicked.connect(
                lambda _checked=False, f=finding, s=repair,
                rl=result_label, rb=repair_btn:
                    self._on_repair_clicked(f, s, rl, rb))
            left.addWidget(repair_btn,
                           alignment=Qt.AlignmentFlag.AlignLeft)
        elif repair is None:
            no_repair = QLabel(
                "No automatic repair — this one needs you. "
                + self._no_repair_reason(finding))
            no_repair.setTextFormat(Qt.TextFormat.PlainText)
            no_repair.setObjectName("muted")
            no_repair.setWordWrap(True)
            left.addWidget(no_repair)
        # UI Phase 4 (D-P4-27): the W10 card, linked from
        # findings — a dependency FAIL gains "Repair from
        # pristine…" beside its fix text; an integrity finding
        # gains "Verify install". (check_integrity verdicts
        # WARN, never FAIL, by design — so the link is keyed
        # to the integrity finding at either severity; a
        # FAIL-only rule would show it never.)
        if (str(finding.get("status", "")) == "FAIL"
                and str(finding.get("label", "")).startswith(
                    "Dependency: ")):
            w10_btn = QPushButton("Repair from pristine…")
            w10_btn.clicked.connect(
                lambda _checked=False, rl=result_label:
                    self._on_w10_repair(rl))
            left.addWidget(w10_btn,
                           alignment=Qt.AlignmentFlag.AlignLeft)
        elif str(finding.get("label", "")) == "Install-tree integrity":
            w10_btn = QPushButton("Verify install")
            w10_btn.clicked.connect(
                lambda _checked=False, rl=result_label:
                    self._on_w10_verify(rl))
            left.addWidget(w10_btn,
                           alignment=Qt.AlignmentFlag.AlignLeft)
        left.addWidget(result_label)
        row_layout.addLayout(left, stretch=1)
        # The navigation button is the repair for "Stored brain"
        # (kind "nav"); for a finding with a real repair it is
        # suppressed — the repair IS the action, and a second
        # button starting the same download would be a trap.
        step_action = self._next_step(
            str(finding.get("label") or ""))
        if repair is not None and repair.get("kind") != "nav":
            step_action = None
        if step_action is not None:
            btn = QPushButton(step_action[0])
            # D-08: a nav click never raises out of the slot — a
            # window without the target method reports the failure
            # on the card instead. (The guard lives here, where
            # the button is wired: _next_step's lambdas have no
            # widget in scope to report on.)
            nav_label = QLabel("")
            nav_label.setObjectName("muted")
            nav_label.setWordWrap(True)
            nav_label.hide()

            def _on_nav_clicked(_checked=False,
                                action=step_action[1],
                                label=nav_label):
                try:
                    action()
                except Exception as exc:  # noqa: BLE001 — report,
                    label.setText(  # never raise.
                        f"Couldn't open that page. {plain_error_text(exc)}")
                    label.show()

            btn.clicked.connect(_on_nav_clicked)
            row_layout.addWidget(btn)
            row_layout.addWidget(nav_label)
        return row

    def _on_repair_clicked(self, finding, spec, result_label, button):
        """Scope first, confirm (default No; typed-confirm for
        destructive ones), progress while it runs, result, then
        verification by re-running the check. One repair at a
        time; no repair-all button (D-P4-16)."""
        if self._repair_running:
            result_label.setText(
                "A repair is already running — one at a time.")
            result_label.show()
            return
        title = f"Repair: {finding.get('label', '')}"
        body = spec["scope"]
        if spec.get("warning"):
            body += "\n\n" + spec["warning"]
        if spec["kind"] == "receipt":
            dialog = _RepairTypedConfirmDialog(
                self, title=title, body=body, word="Repair",
                button_text="Back up + recreate")
            dialog.finished.connect(dialog.deleteLater)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                result_label.setText("Repair cancelled.")
                result_label.show()
                return
        else:
            try:
                ok = HudDialog.confirm(self, title, body)
            except Exception:  # noqa: BLE001 — no dialog: No
                ok = False
            if not ok:
                result_label.setText("Repair cancelled.")
                result_label.show()
                return
        self._repair_running = True
        button.setEnabled(False)
        button.setText("Working…")
        result_label.setText("Working…")
        result_label.show()
        # The download repair is async (R-P4-B): it starts the
        # background download and returns at once — the card
        # shows PENDING until the download finishes, then
        # verifies. Every other repair runs in a worker thread.
        if spec["kind"] == "download":
            self._start_download_repair(finding, spec, result_label,
                                        button)
            return
        worker = _RepairWorker(
            self, fn=lambda: self._run_sync_repair(spec))
        worker.done.connect(
            lambda result, f=finding, s=spec, rl=result_label,
            b=button: self._on_repair_done(result, f, s, rl, b))
        worker.finished.connect(worker.deleteLater)
        self._repair_worker = worker
        worker.start()

    def _run_sync_repair(self, spec):
        """One synchronous repair, off the GUI thread. Returns
        {"ok", "evidence"} — evidence names what changed,
        never a secret value (D-P4-23)."""
        kind = spec["kind"]
        if kind == "pip":
            if getattr(sys, "frozen", False):
                return {"ok": False,
                        "evidence": "the frozen app has no pip to "
                                    "install it with"}
            _recorded = True
            try:
                from voice_assistant.core.gui_facade import (
                    record_family as _rf)
                _rf.record_egress_quiet(
                    "download-site", "download-request",
                    purpose="to install the missing package you "
                            "approved in Doctor")
            except Exception:  # noqa: BLE001
                _recorded = False
            _note = ("" if _recorded else
                     " (the download could not be recorded "
                     "in the ledger)")
            if spec.get("spec") not in set(
                    self._pip_repair_specs().values()):
                return {"ok": False,
                        "evidence": "that package is outside "
                                    "VYUK's declared dependency "
                                    "set, so no repair ran"}
            try:
                proc = subprocess.run(
                    [sys.executable, "-m", "pip", "install",
                     spec["spec"]],
                    capture_output=True, text=True, timeout=600)
            except subprocess.TimeoutExpired:
                return {"ok": False,
                        "evidence": f"pip install {spec['spec']} "
                                    "timed out after 10 minutes"}
            except Exception as exc:  # noqa: BLE001
                return {"ok": False,
                        "evidence": f"pip could not start. {plain_error_text(exc)}"}
            if proc.returncode == 0:
                return {"ok": True,
                        "evidence": f"Installed {spec['spec']}"
                                    + _note}
            tail = [ln.strip() for ln in
                    (proc.stderr or proc.stdout or "")
                    .splitlines() if ln.strip()]
            _tail = ""
            if tail:
                try:
                    _tail = _redact_report_text(tail[-1])
                except Exception:  # noqa: BLE001
                    _tail = "pip reported an error"
                _tail = " ".join(str(_tail).split())[:160]
            return {"ok": False,
                    "evidence": f"pip install {spec['spec']} failed"
                    + (f": {_tail}" if _tail else "") + _note}
        # D-06: no chmod branch — _repair_for never returns a
        # chmod repair anymore (os.chmod is a no-op for Windows
        # ACLs); a stale spec falls through to "unknown repair
        # kind" below instead of reporting a false success.
        if kind == "receipt":
            return self._run_receipt_repair()
        return {"ok": False, "evidence": "unknown repair kind"}

    def _data_dir_repair_path(self, spec):
        """The folder a data-dir repair may chmod: the one the
        finding names, and only if it IS VYUK's own data folder
        (doctor.py's ROOT/data). Anything else reads as
        unresolvable — a repair never chmods a path the check
        didn't name."""
        raw = str(spec.get("path", "")).strip()
        if not raw:
            return None
        try:
            from pathlib import Path as _Path
            path = _Path(raw)
            from voice_assistant import doctor as _doctor
            data_dir = _Path(getattr(_doctor, "ROOT", "")) / "data"
        except Exception:  # noqa: BLE001 — unresolvable
            return None
        try:
            if path.resolve() != data_dir.resolve():
                return None
        except Exception:  # noqa: BLE001 — unresolvable
            return None
        if not path.is_dir():
            return None
        return str(path)

    def _run_receipt_repair(self):
        """Back the corrupt receipt store up beside itself and
        remove it, so VYUK recreates an empty store on the next
        tool call. The backup keeps the corrupt file for
        inspection; a failed back-up removes nothing."""
        try:
            try:
                from voice_assistant import doctor as _doctor
            except ImportError:
                import doctor as _doctor
            store = _doctor._receipt_store_path()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False,
                    "evidence": f"could not resolve the receipt "
                                f"store. {plain_error_text(exc)}"}
        if store.is_symlink():
            return {"ok": False,
                    "evidence": "the receipt store is a link to "
                                "another file — nothing was "
                                "backed up or removed"}
        if not store.is_file():
            return {"ok": False,
                    "evidence": "the receipt store is already gone "
                                "— nothing to back up"}
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = store.with_name(store.name + f".bak-{stamp}")
        _n = 1
        while backup.exists() or backup.is_symlink():
            _n += 1
            backup = store.with_name(
                store.name + f".bak-{stamp}-{_n}")
        try:
            import hashlib as _hashlib
            import os as _os
            _before = _hashlib.sha256(
                store.read_bytes()).hexdigest()
            _fd = _os.open(backup, _os.O_WRONLY | _os.O_CREAT
                           | _os.O_EXCL, 0o600)
            try:
                with _os.fdopen(_fd, "wb") as _out:
                    _out.write(store.read_bytes())
            except Exception:
                raise
            if _hashlib.sha256(
                    backup.read_bytes()).hexdigest() != _before:
                raise OSError("the back-up copy is incomplete")
            if _hashlib.sha256(
                    store.read_bytes()).hexdigest() != _before:
                raise OSError("the store changed during the "
                              "back-up, so it was not removed")
            store.unlink()
        except Exception as exc:  # noqa: BLE001
            _left = ""
            try:
                if backup.exists() and store.exists():
                    backup.unlink()
                    _left = " The partial back-up was removed."
            except Exception:  # noqa: BLE001
                _left = (f" A partial back-up remains at "
                         f"{backup.name}.")
            return {"ok": False,
                    "evidence": "back-up failed, the store was "
                                "not removed. "
                                + plain_error_text(exc) + _left}
        return {"ok": True,
                "evidence": f"Backed up to {backup.name} and removed "
                            "the corrupt store — VYUK recreates it "
                            "on the next tool call"}

    def _on_repair_done(self, result, finding, spec, result_label,
                        button):
        self._repair_worker = None
        button.setText(spec["verb"])
        button.setEnabled(True)
        if not isinstance(result, dict):
            result = {"ok": False,
                      "evidence": "the repair returned no result"}
        _evidence = " ".join(
            str(result.get("evidence") or "").split())[:300]
        if result.get("ok") is True:
            result_label.setText(f"Done: {_evidence}")
        else:
            result_label.setText(
                f"Repair failed: {_evidence}")
            result_label.show()
            self._repair_running = False
            return
        result_label.show()
        self._verify_repair(finding, spec, result_label)

    def _verify_repair(self, finding, spec, result_label):
        """Re-run the finding's check and write its new verdict
        onto the card (D-P4-16/D-P4-23)."""
        base = result_label.text()
        self._verify_base = (result_label, base)
        result_label.setText(base + "\nRe-checking…")
        worker = _DoctorWorker(self, checks=[spec["verify_check"]])
        worker.done.connect(
            lambda payload, f=finding, s=spec, rl=result_label:
                self._on_verify_done(payload, f, s, rl))
        worker.finished.connect(worker.deleteLater)
        self._verify_worker = worker
        worker.start()

    def _on_verify_done(self, payload, finding, spec, result_label):
        self._verify_worker = None
        self._repair_running = False
        _when = datetime.datetime.now().strftime("%H:%M:%S")
        base = ""
        if getattr(self, "_verify_base", None) is not None:
            _rl, base = self._verify_base
            self._verify_base = None
        else:
            base = result_label.text()
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            _err = ""
            if isinstance(payload, dict):
                _err = " ".join(str(
                    payload.get("error") or "unknown").split())
            result_label.setText(
                base + "\nVerification couldn't run: "
                + (_err or "unknown")[:120])
            return
        label = spec["verify_label"]
        _findings = payload.get("findings")
        if not isinstance(_findings, list):
            _findings = []
        _findings = [f for f in _findings if isinstance(f, dict)]
        _counts = (payload.get("check_counts")
                   or payload.get("counts") or {})
        _total = 0
        if isinstance(_counts, dict):
            for _k in ("PASS", "WARN", "FAIL"):
                _v = _counts.get(_k)
                if isinstance(_v, int) and not isinstance(_v, bool):
                    _total += max(0, _v)
        if not _total:
            result_label.setText(
                base + "\nVerification inconclusive: the "
                f"re-check of {spec['verify_check']} produced "
                f"no verdict ({_when})")
            return
        _bad_counts = 0
        if isinstance(_counts, dict):
            for _k in ("WARN", "FAIL"):
                _v = _counts.get(_k)
                if isinstance(_v, int) and not isinstance(_v, bool):
                    _bad_counts += max(0, _v)
        if _bad_counts and not _findings:
            result_label.setText(
                base + "\nVerification inconclusive: the "
                f"re-check counts report {_bad_counts} "
                f"warning/failure verdict(s) but no finding "
                f"was returned ({_when})")
            return
        new = None
        for f in _findings:
            if str(f.get("label", "")) == label:
                new = f
                break
        if new is None and _findings:
            _worst = ("FAIL" if any(
                f.get("status") == "FAIL" for f in _findings)
                else "WARN")
            result_label.setText(
                base + f"\nRe-checked: {label} no longer "
                f"reports, but {spec['verify_check']} still "
                f"reports {_worst} ({_when})")
        elif new is None:
            result_label.setText(
                base + f"\nRe-checked: PASS — {label} "
                f"({spec['verify_check']}, {_when})")
        else:
            _status = new.get("status")
            if _status not in ("PASS", "WARN", "FAIL"):
                _status = "?"
            result_label.setText(
                base + f"\nRe-checked: {_status} — "
                f"{label} ({spec['verify_check']}, {_when})")

    # ------------------------------------------- download repair
    def _start_download_repair(self, finding, spec, result_label,
                               button):
        """Start the Connect-path download (R-P4-B): async, so
        the card shows PENDING until the download finishes and
        only then verifies — never a mid-download verdict."""
        try:
            from voice_assistant.core.gui_facade import downloads
        except Exception as exc:  # noqa: BLE001
            result_label.setText(f"Download failed to start. {plain_error_text(exc)}")
            self._repair_running = False
            button.setEnabled(True)
            button.setText(spec["verb"])
            return
        self._download_repair = (finding, spec, result_label, button)
        self._download_last_line = ""

        def progress(line):
            # Runs on the download thread — hop to the GUI thread
            # through the page's signal.
            try:
                self.repair_download_progress.emit(str(line))
            except Exception:  # noqa: BLE001 — a progress line
                pass  # never kills the run

        def done(lines):
            try:
                self.repair_download_done.emit(list(lines or []))
            except Exception:  # noqa: BLE001
                pass

        try:
            started = downloads.start(progress, done)
        except Exception as exc:  # noqa: BLE001
            result_label.setText(f"Download failed to start. {plain_error_text(exc)}")
            self._repair_running = False
            button.setEnabled(True)
            button.setText(spec["verb"])
            return
        if started is not True:
            # A download is already running — the same path
            # Connect uses refuses a second one. The card stays
            # PENDING: it re-verifies when the running download
            # finishes or on the next visit (this repair's done
            # callback only fires for a run it started).
            result_label.setText(
                "A download is already running — verification "
                "PENDING until it lands; re-check on the next visit.")
            self._repair_running = False
            button.setEnabled(True)
            button.setText(spec["verb"])
            return
        result_label.setText(
            "Download started — re-check after it lands "
            "(verification PENDING).")

    @Slot(str)
    def _on_download_progress(self, line):
        if getattr(self, "_download_repair", None) is None:
            return
        _finding, _spec, result_label, _button = self._download_repair
        self._download_last_line = line
        result_label.setText(
            "Downloading… "
            + " ".join(str(line).split())[:120]
            + "\n(verification PENDING — re-check after it lands)")

    @Slot(list)
    def _on_download_done(self, lines):
        if getattr(self, "_download_repair", None) is None:
            return
        finding, spec, result_label, button = self._download_repair
        self._download_repair = None
        button.setEnabled(True)
        button.setText(spec["verb"])
        last = ""
        for line in reversed(lines or []):
            if str(line).strip():
                last = " ".join(str(line).split())
                break
        _low = last.lower()
        if not last:
            result_label.setText(
                "Download ended without a result line — "
                "re-checking what is on disk.")
        elif (_low.startswith(("error", "failed", "failure"))
                or (" error" in _low
                    and "no error" not in _low
                    and "0 error" not in _low)
                or "paused" in _low
                or "cancelled" in _low or "canceled" in _low):
            result_label.setText(f"Download ended: {last[:160]}")
        else:
            result_label.setText("Download finished.")
        self._verify_repair(finding, spec, result_label)

    # ------------------------------------------------------------ W10 links
    def _on_w10_verify(self, result_label):
        """D-P4-27: an integrity finding's "Verify install" link
        runs the W10 card's verify and mirrors its status line
        onto the finding card."""
        try:
            self._window._w10_doctor_verify()
            _label = getattr(self._window, "_w10_doctor_status", None)
            status = str(_label.text() or "") if _label is not None else ""
        except Exception as exc:  # noqa: BLE001
            status = f"Install verify failed. {plain_error_text(exc)}"
        result_label.setText(
            status or "Verify install ran — see the Distribution "
                     "& repair card below.")
        result_label.show()

    def _on_w10_repair(self, result_label):
        """D-P4-27: a dependency FAIL's "Repair from pristine…"
        link runs the W10 card's repair (caller-supplied
        pristine source) and mirrors its status line."""
        try:
            self._window._w10_doctor_repair()
            _label = getattr(self._window, "_w10_doctor_status", None)
            status = str(_label.text() or "") if _label is not None else ""
        except Exception as exc:  # noqa: BLE001
            status = f"Repair failed. {plain_error_text(exc)}"
        result_label.setText(
            status or "Repair ran — see the Distribution "
                     "& repair card below.")
        result_label.show()

    # ------------------------------------------------------------ export
    def _on_export_clicked(self):
        """D-P4-18/D-P4-24: export the full text report to a file
        the user picks, redacted (the same presence-only rule
        the checks apply, re-applied at the boundary). Blocked
        in private mode — content goes, statuses stay."""
        try:
            from voice_assistant.core.gui_facade import (
                private_mode as _private_mode)
            _private = _private_mode.private_mode_on() is not False
        except Exception:  # noqa: BLE001 — a broken read reads private
            _private = True
        if _private:
            self.export_result.setText(
                "Export is blocked while private mode is on.")
            return
        if not isinstance(self._last_report_text, str) \
                or not self._last_report_text.strip():
            self.export_result.setText(
                "Run the checks first — there is no report to "
                "export yet.")
            return
        # P9: the export picker is an in-theme preamble now,
        # not a bare native dialog.
        path = HudDialog.pick_file(
            self, "Export Doctor report",
            "Choose where to save the Doctor report. It is a "
            "plain-text file you can read or share.",
            "Text files (*.txt);;All files (*)", save=True,
            initial="vyuk-doctor-report.txt")
        if not path:
            return
        _tmp = None
        try:
            if not isinstance(path, str) or not path.strip():
                raise ValueError("no export file was chosen")
            if os.path.isdir(path):
                raise ValueError("the chosen export path is a folder")
            _redacted = _redact_report_text(self._last_report_text)
            _replaced = os.path.lexists(path)
            _tmp = f"{path}.vyuk-tmp"
            if os.path.islink(_tmp):
                os.unlink(_tmp)
            _fd = os.open(
                _tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(_fd, "w", encoding="utf-8") as fh:
                fh.write(_redacted)
            os.replace(_tmp, path)
            _tmp = None
            _kind = ("Report" if getattr(
                self, "_last_report_ok", False) is True
                else "Partial report from a failed run")
            _scope = getattr(self, "_last_report_scope", "")
            _scope = " ".join(_scope.split())[:120] \
                if isinstance(_scope, str) else ""
            if _scope:
                _kind += f" ({_scope})"
            _stamp = getattr(self, "_last_report_stamp", "")
            _stamp = " ".join(_stamp.split())[:80] \
                if isinstance(_stamp, str) else ""
            _when = f" (run {_stamp})" if _stamp else ""
            _over = " It replaced the existing file." if _replaced else ""
            self.export_result.setText(
                f"{_kind}{_when} exported to {path}, with "
                f"secrets, emails and paths redacted.{_over}")
        except Exception as exc:  # noqa: BLE001
            try:
                if _tmp:
                    os.unlink(_tmp)
            except Exception:  # noqa: BLE001
                pass
            self.export_result.setText(f"Export failed. {plain_error_text(exc)}")

    def _on_send_diagnostics(self):
        """Phase 18 §6b (installer plan D-DIST-3): preview, then
        save. The preview is exactly what the report carries —
        version + Doctor summary + ledger excerpt, nothing else
        — in a read-only text view with Save / Cancel (Cancel
        is the default; nothing is written unless the user
        approves). On Save the report file lands under
        data/diagnostics/ and a ledger entry names the file.
        Blocked in private mode, like Export: the ledger
        excerpt is still sentences, but private mode means
        nothing leaves the machine's own records at all."""
        try:
            from voice_assistant.core.gui_facade import (
                private_mode as _private_mode)
            _private = _private_mode.private_mode_on() is not False
        except Exception:  # noqa: BLE001 — a broken read reads private
            _private = True
        if _private:
            self.export_result.setText(
                "Diagnostics are blocked while private mode is on.")
            return
        if not isinstance(self._last_report_text, str) \
                or not self._last_report_text.strip():
            self.export_result.setText(
                "Run the checks first — there is no Doctor summary "
                "to send yet.")
            return
        try:
            from voice_assistant.core.gui_facade import (
                VERSION as _VERSION, feedback_report as _fr,
                record_family as _rf)
        except Exception:  # noqa: BLE001 — no report, no dialog
            self.export_result.setText(
                "Diagnostics are unavailable right now.")
            return
        _all_doctor_lines = [line.strip() for line in
                             str(self._last_report_text).splitlines()
                             if line.strip()]
        _summary_lines = [ln for ln in _all_doctor_lines
                          if ln.startswith(
                              ("SUMMARY:", "CHECK_SUMMARY:",
                               "Result:"))]
        if len(_all_doctor_lines) <= 40:
            doctor_lines = _all_doctor_lines
            _doctor_cut = 0
        else:
            _head = [ln for ln in _all_doctor_lines
                     if ln not in _summary_lines][:36]
            doctor_lines = _head + _summary_lines[:4]
            _doctor_cut = (len(_all_doctor_lines)
                           - len(doctor_lines))
        _ledger_failed = False
        _ledger_more = False
        try:
            _entries = _rf.ledger_entries(limit=21)
            _ledger_more = len(_entries) > 20
            ledger_sentences = [
                sentence for sentence in (
                    _rf.ledger_entry_sentence(entry)
                    for entry in _entries[:20])
                if sentence][:20]
        except Exception:  # noqa: BLE001 — named in the preview
            ledger_sentences = []
            _ledger_failed = True
        _notes = []
        if _doctor_cut:
            _notes.append(
                f"Doctor summary truncated: {_doctor_cut} more "
                "line(s) are in the full Doctor report, not here.")
        _scope = getattr(self, "_last_report_scope", "")
        if _scope:
            _notes.append(
                f"Doctor summary covers {_scope}; the other "
                "categories did not run.")
        if _ledger_failed:
            _notes.append(
                "Ledger excerpt could not be read, so none is "
                "included.")
        elif _ledger_more:
            _notes.append(
                "Ledger excerpt shows the newest 20 entries; "
                "older entries are not included.")
        if not getattr(self, "_last_report_ok", False):
            _notes.append(
                "Doctor summary is from a failed run and may "
                "be partial.")
        try:
            report = _fr.build_diagnostics_report(
                doctor_lines=doctor_lines + _notes,
                ledger_sentences=ledger_sentences)
        except Exception:  # noqa: BLE001 — a bad line blocks
            self.export_result.setText(  # the save, never the UI
                "Diagnostics could not be prepared — nothing saved.")
            return
        preview = "\n".join(
            ["VYUK %s" % str(_VERSION),
             "Generated %s" % str(report["generated_at"]),
             "",
             "Doctor summary:"] + list(report["doctor"])
            + ["", "Ledger excerpt:"] + list(report["ledger"])
            + ["",
               "This file is saved on your machine — nothing is "
               "uploaded. Send it to support yourself."])
        dialog = HudDialog(self, title="Send diagnostics",
                           eyebrow="DIAGNOSTICS")
        dialog.add_title("Send diagnostics")
        dialog.add_body(
            "This is everything the report will contain — "
            "version, Doctor summary and ledger excerpt, nothing "
            "else. Save it as a file you can send to support.")
        view = QTextEdit()
        view.setAccessibleName("Support report preview")
        view.setTabChangesFocus(True)
        view.setReadOnly(True)
        view.setPlainText(preview)
        dialog.content_layout().addWidget(view)
        dialog.add_buttons([
            ("save", "Save report", "accept", False, False),
            ("cancel", "Cancel", "reject", True, False),
        ])
        dialog.finished.connect(dialog.deleteLater)
        if dialog.exec() != QDialog.Accepted:
            return
        written = _fr.write_diagnostics_report(report)
        if written is None:
            self.export_result.setText(
                "Diagnostics could not be saved — nothing sent.")
            return
        try:
            _rf.record_diagnostics_report(written.name)
            _recorded = ""
        except Exception:  # noqa: BLE001 — file still saved
            _recorded = (" The save could not be recorded in "
                         "the ledger.")
        self.export_result.setText(
            f"Diagnostics saved to {written} — send that file to "
            f"support yourself.{_recorded}")

    # ------------------------------------------------------------ Pulse hook
    def highlight_finding(self, label: str):
        """Pulse's "Open in Doctor ›" hook (D-P4-07): scroll the
        finding's card into view and edge it briefly. A label
        with no card (no finding by that name) does nothing —
        the word stays text on Pulse, as the mapping table says."""
        card = self._finding_cards.get(str(label or ""))
        if card is None:
            return
        try:
            # P4: the findings list is no longer its own scroll
            # area (no scroll-in-scroll) — the page's outer scroll
            # is the one that moves, and QWidget.ensureVisible
            # finds the nearest enclosing scroll area itself.
            card.ensureVisible()
        except Exception:  # noqa: BLE001 — best-effort
            pass
        try:
            # P4: the highlight is a property now — the page
            # sheet's selector edges the card, and _clear_highlight
            # clears the property (re-polish so the sheet
            # re-evaluates). The scroll itself is card.ensureVisible
            # above: the findings list is no longer its own scroll
            # area (no scroll-in-scroll) — the page's outer scroll
            # is the one that moves.
            card.setProperty("highlighted", True)
            card.style().unpolish(card)
            card.style().polish(card)
            QTimer.singleShot(
                2000, lambda: self._clear_highlight(card))
        except Exception:  # noqa: BLE001 — best-effort
            pass

    def _clear_highlight(self, card):
        try:
            card.setProperty("highlighted", False)
            card.style().unpolish(card)
            card.style().polish(card)
        except Exception:  # noqa: BLE001 — the card may be gone
            pass

    def _on_report_toggled(self):
        visible = not self.report_view.isVisible()
        self.report_view.setVisible(visible)
        self.report_toggle.setText(
            "Full report ▾" if visible else "Full report ▸")
