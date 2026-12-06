"""The crash dialog (Wave 4e, W-22, owner decision D-22).

Built, never exec'd, by :func:`build_crash_dialog` — the startup
check presents it (see :func:`present_crash_dialog`). It says what
happened (``core/crash_dialog.py``'s text), what was NOT recorded,
and offers two things: "Send crash report" — the existing frozen
bundle export (``gui/window_trust.py``: the preview shown in the
dialog is exactly what ships, and nothing ships without the owner
choosing Send) — or "Continue" (just carry on; the crash stays
recorded locally either way). The dialog decides nothing itself:
it returns the chosen outcome and the caller resolves it. An
empty/no-crash build shows the clean-shutdown state, never a bare
sentence.
"""

from __future__ import annotations


def build_crash_dialog(window, signature=None, *, data_dir=None):
    """Build the crash dialog (no exec — testable).

    ``signature`` is the pending crash record from
    ``core/crash_dialog.pending_crash`` (or None for the
    clean-shutdown state). The dialog carries ``_crash_signature``,
    ``_crash_prepared`` (the frozen bundle + preview + sha256 for
    the Send path, or None) and ``_crash_outcome`` ("send" |
    "continue" | None). Raises on a build failure (the caller
    treats that as "no dialog", never as a decision).
    """
    from PySide6.QtWidgets import QHBoxLayout, QPushButton

    from .design_system.dialogs import HudDialog

    from voice_assistant.core import crash_dialog as _cd

    if signature is None:
        try:
            signature = _cd.pending_crash()
        except Exception:  # noqa: BLE001 — no pending crash, clean state
            signature = None
    dlg = HudDialog(window, title="VYUK — crashed last time",
                    severity="warning")
    dlg.add_title("VYUK crashed last time",
                  eyebrow="CRASH — NOTHING YOU SAID WAS RECORDED")
    dlg.add_body(_cd.crash_dialog_text(signature))
    prepared = None
    if signature is not None:
        try:
            from .window_trust import (
                build_report_bundle, prepare_report_export)
            from voice_assistant.core.gui_facade import (
                feedback_report as _fr)
            # The pending record carries "unseen_count" for the
            # dialog text — the report shape is closed, so the
            # bundle gets the record without it. Re-validated here
            # before assembly: a report that carries content is
            # refused, never silently downgraded.
            report = {k: v for k, v in signature.items()
                      if k in _fr.REPORT_KEYS}
            if _fr.report_carries_no_content(report):
                prepared = prepare_report_export(
                    build_report_bundle(crash=report))
                dlg.add_details(prepared["preview"])
        except Exception:  # noqa: BLE001 — no preview, Send still
            prepared = None  # offers the bundle build at send time
    row = QHBoxLayout()
    row.addStretch(1)

    def _choose(action):
        dlg._crash_outcome = action
        dlg.accept()

    if signature is not None:
        btn_send = QPushButton("Send crash report")
        btn_send.clicked.connect(lambda: _choose("send"))
        row.addWidget(btn_send)
    btn_continue = QPushButton("Continue")
    btn_continue.clicked.connect(lambda: _choose("continue"))
    row.addWidget(btn_continue)
    dlg.content_layout().addLayout(row)
    dlg._crash_signature = signature
    dlg._crash_prepared = prepared
    dlg._crash_outcome = None
    return dlg


def present_crash_dialog(window, signature=None, *, data_dir=None):
    """Show the crash dialog, GUI thread only.

    Returns ("send", prepared) for an explicit Send (the caller
    asks for a save path and exports the frozen preview), or
    ("continue", None) for Continue / window close / dialog
    failure. This function presents ONLY — the caller acknowledges
    the crash (``core/crash_dialog.acknowledge_pending``) and
    resolves the choice.
    """
    from PySide6.QtWidgets import QDialog

    try:
        dlg = build_crash_dialog(window, signature=signature,
                                 data_dir=data_dir)
    except Exception:  # noqa: BLE001 — a broken popup decides nothing
        return ("continue", None)
    try:
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return ("continue", None)
    except Exception:  # noqa: BLE001 — a broken popup decides nothing
        return ("continue", None)
    outcome = getattr(dlg, "_crash_outcome", None)
    if outcome == "send":
        return ("send", getattr(dlg, "_crash_prepared", None))
    return ("continue", None)
