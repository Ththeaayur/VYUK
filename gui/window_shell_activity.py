# Refactor Phase 1 step 5: ShellMixin panel mixin, moved verbatim from gui/window_shell.py.
from pathlib import Path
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

from .plain_error import plain_error_text
from .design_system.dialogs import HudDialog

class ShellActivityMixin:


    def _show_recent_activity(self):
        """S12 (S2): the activity log, readable in-app — the
        same lines the get_activity_log skill reads."""
        from voice_assistant.core.gui_facade import DATA_DIR

        dlg = QDialog(self)
        dlg.setWindowTitle("Recent activity")
        dlg.resize(720, 480)
        lay = QVBoxLayout(dlg)
        view = QPlainTextEdit()
        view.setAccessibleName("Recent activity")
        view.setTabChangesFocus(True)
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        lay.addWidget(view, stretch=1)
        row = QHBoxLayout()
        btn_refresh = QPushButton("Refresh")
        row.addWidget(btn_refresh)
        row.addStretch()
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(dlg.accept)
        # UI interaction slice: the read-only dialog's safe button
        # is the default — Enter closes.
        btn_close.setDefault(True)
        row.addWidget(btn_close)
        lay.addLayout(row)

        def _fill():
            log = Path(DATA_DIR) / "activity.log"
            try:
                with open(log, "rb") as handle:
                    handle.seek(0, 2)
                    size = handle.tell()
                    handle.seek(max(0, size - 1048576))
                    lines = handle.read().decode(
                        "utf-8", errors="replace").splitlines()
            except Exception:
                lines = []
            view.setPlainText(
                "\n".join(lines[-200:]) if lines else
                "No activity logged yet.")
            bar = view.verticalScrollBar()
            bar.setValue(bar.maximum())

        btn_refresh.clicked.connect(_fill)
        _fill()
        dlg.finished.connect(dlg.deleteLater)
        dlg.exec()


    def _export_chat(self):
        widgets_fn = getattr(self, "_chat_message_widgets", None)
        items = widgets_fn() if widgets_fn is not None else []
        if not items:
            items = [(b, getattr(b, "_plain_text", ""))
                     for b in self._chat_bubbles()]
        if not items:
            self._notify(
                "Nothing to export yet — the conversation is empty.")
            return
        path = HudDialog.pick_file(
            self, "Export conversation",
            "Choose where to save the conversation as a readable "
            "Markdown file — who said what, and when.",
            "Markdown files (*.md);;Text files (*.txt)", save=True,
            initial="visor-conversation.md")
        if not path:
            return
        import os as _os
        import re as _re
        replaced = Path(path).exists()
        parts = ["# Conversation with VYUK", ""]
        exported = 0
        for widget, plain in items:
            if widget.objectName() == "resultCard":
                title = " ".join(str(getattr(
                    widget, "_card_title", "")).split())[:200]
                head = f"**Result: {title}**" if title else "**Result**"
                body_parts = []
                answer = getattr(widget, "_card_answer", "")
                body_text = getattr(widget, "_card_body", "")
                if isinstance(answer, str) and answer.strip():
                    body_parts.append(answer)
                if isinstance(body_text, str) and body_text.strip():
                    body_parts.append(body_text)
                body = "\n\n".join(body_parts)
            elif widget.objectName() == "systemLine":
                head = "**System**"
                body = widget.text()
            else:
                b = widget
                who = " ".join(
                    b.who_lbl.text().split()).replace("*", "")[:80]
                when = " ".join(
                    b.time_lbl.text().split()).replace("*", "")[:40]
                head = f"**{who}**" + (f" · {when}" if when else "")
                status_kind = getattr(b, "_status_kind", "")
                if getattr(b, "_stream_lbl", None) is not None:
                    head += " (still streaming - partial)"
                elif status_kind == "queued":
                    head += " (queued - not sent yet)"
                elif status_kind == "failed":
                    head += " (failed)"
                elif status_kind == "stopped":
                    head += " (stopped)"
                if getattr(b, "_pinned", False):
                    head += " (pinned)"
                count = getattr(b, "_version_count", 1)
                active = getattr(b, "_version_active", 0)
                if isinstance(count, int) and count > 1:
                    head += (
                        f" (version {active + 1} of {count} - "
                        "other versions not exported)")
                body = b._plain_text if isinstance(
                    getattr(b, "_plain_text", ""), str) else ""
                quote = getattr(b, "_quote_text", "")
                if isinstance(quote, str) and quote.strip():
                    body = ("> " + " ".join(quote.split())[:500]
                            + "\n\n" + body)
                if getattr(b, "_has_image", False):
                    body = (body + "\n[image]").strip()
                source = getattr(b, "_source_text", "")
                if isinstance(source, str) and source.strip():
                    body = (body + "\nSource: "
                            + " ".join(source.split())[:500]).strip()
                if status_kind == "failed" and not body.strip():
                    status_text = getattr(b, "_status_text", "")
                    body = status_text if isinstance(
                        status_text, str) else ""
            body = _re.sub(
                r"(?m)^(\*\*[^*\n]+\*\*(?: · [^\n]*)?)$",
                r"\\\1", body)
            parts.append(head)
            parts.append("")
            parts.append(body)
            parts.append("")
            exported += 1
        tmp_path = str(path) + ".tmp"
        try:
            Path(tmp_path).write_text(
                "\n".join(parts), encoding="utf-8")
            _os.replace(tmp_path, path)
        except Exception as e:  # noqa: BLE001
            try:
                Path(tmp_path).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
            self._notify(f"Couldn't write the file. {plain_error_text(e)}")
            return
        note = " Replaced the existing file." if replaced else ""
        pruned = getattr(self, "_chat_pruned_count", 0)
        if isinstance(pruned, int) and pruned > 0:
            note += (
                f" {pruned} older hidden messages were "
                "not exported.")
        self._notify(
            f"Conversation saved to {Path(path).name} - "
            f"{exported} messages from the visible "
            f"conversation.{note}")


    def _composer_recall(self, step):
        """S12 (C2): walk the sent-message history for the
        composer's Up/Down keys. Returns the line to show, or
        None to leave the keypress alone (a draft is being
        typed, or there is nothing to recall)."""
        hist = getattr(self, "_sent_history", None) or []
        if not hist:
            return None
        idx = getattr(self, "_recall_idx", None)
        if idx is None:
            if self.input_cmd.text().strip():
                return None
            idx = len(hist)
        idx = max(0, min(len(hist), idx + step))
        self._recall_idx = idx
        if idx >= len(hist):
            self._recall_idx = None
            return ""
        return hist[idx]


    def _toggle_summon(self):
        """Ctrl+Shift+Space (v4.1): hide VYUK if she is front and centre,
        otherwise summon her. The hotkey daemon calls this via the
        summon_requested signal, so it always runs on the GUI thread."""
        if self.isVisible() and not self.isMinimized() and self.isActiveWindow():
            self.hide()
        else:
            if self.isMinimized():
                self.showNormal()
            self._tray_open()
            # Conversion Wave 9: the floating summon window, placed
            # on the cursor's monitor work area (re-validated on
            # every summon). Dispatch from it is gated, never
            # executed by the window itself.
            try:
                from .w9_wiring_summon import show_summon_window
                show_summon_window(self)
            except Exception:  # noqa: BLE001 — summon never breaks summon
                pass
