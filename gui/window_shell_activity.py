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
        try:
            items = widgets_fn() if widgets_fn is not None else []
        except Exception:
            items = []
        if not isinstance(items, (list, tuple)) or not items:
            try:
                items = [(b, getattr(b, "_plain_text", ""))
                         for b in self._chat_bubbles()]
            except Exception:
                items = []
        items = [pair for pair in items
                 if isinstance(pair, (list, tuple)) and len(pair) == 2
                 and pair[0] is not None]
        _seen_widgets = set()
        _unique_items = []
        for _pair in items:
            if id(_pair[0]) in _seen_widgets:
                continue
            _seen_widgets.add(id(_pair[0]))
            _unique_items.append(_pair)
        items = _unique_items[:2000]
        if not items:
            self._notify(
                "Nothing to export yet \u2014 the conversation is empty.")
            return
        import os as _os
        import re as _re
        import tempfile as _tempfile
        _hidden = {code: " " for code in
                   list(range(0x00, 0x20))
                   + list(range(0x7F, 0xA0))
                   + [0x200B, 0x200C, 0x200D, 0x200E, 0x200F,
                      0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
                      0x2066, 0x2067, 0x2068, 0x2069, 0xFEFF]}

        def _clean_line(value):
            if not isinstance(value, str):
                return ""
            text = " ".join(value.translate(_hidden).split())
            return "".join(
                ch for ch in text
                if not 0xD800 <= ord(ch) <= 0xDFFF)

        def _clean_body(value):
            if not isinstance(value, str):
                return ""
            text = value.translate(
                {code: " " for code in _hidden
                 if code not in (0x0A, 0x09)})
            return "".join(
                ch for ch in text
                if not 0xD800 <= ord(ch) <= 0xDFFF)
        parts = ["# Conversation with VYUK", ""]
        exported = 0
        for widget, plain in items:
            try:
                object_name = widget.objectName()
            except Exception:
                continue
            if object_name == "resultCard":
                title = _clean_line(
                    getattr(widget, "_card_title", ""))[:200]
                title = title.replace("*", "")
                head = f"**Result: {title}**" if title else "**Result**"
                body_parts = []
                answer = getattr(widget, "_card_answer", "")
                body_text = getattr(widget, "_card_body", "")
                if isinstance(answer, str) and answer.strip():
                    body_parts.append(answer)
                if isinstance(body_text, str) and body_text.strip():
                    body_parts.append(body_text)
                body = "\n\n".join(body_parts)
            elif object_name == "systemLine":
                head = "**System**"
                try:
                    body = widget.text()
                except Exception:
                    body = ""
                if not isinstance(body, str):
                    body = ""
            else:
                b = widget
                def _label(attr):
                    try:
                        value = getattr(b, attr).text()
                    except Exception:
                        return ""
                    if not isinstance(value, str):
                        return ""
                    return _clean_line(value).replace("*", "")
                who = _label("who_lbl")[:80] or "Message"
                when = _label("time_lbl")[:40]
                head = f"**{who}**" + (f" \u00b7 {when}" if when else "")
                status_kind = getattr(b, "_status_kind", "")
                if not isinstance(status_kind, str):
                    status_kind = ""
                status_kind = status_kind.strip().lower()
                _stream_lbl = getattr(b, "_stream_lbl", None)
                _streaming = _stream_lbl is not None
                if _streaming:
                    try:
                        if _stream_lbl.isHidden() is True:
                            _streaming = False
                    except Exception:
                        pass
                if _streaming:
                    head += " (still streaming - partial)"
                elif status_kind == "queued":
                    head += " (queued - not sent yet)"
                elif status_kind == "failed":
                    head += " (failed)"
                elif status_kind == "stopped":
                    head += " (stopped)"
                elif status_kind:
                    _safe_status = _re.sub(
                        r"[^a-z0-9 _-]", "", status_kind)[:40].strip()
                    if _safe_status:
                        head += f" ({_safe_status})"
                if getattr(b, "_pinned", False) is True:
                    head += " (pinned)"
                count = getattr(b, "_version_count", 1)
                active = getattr(b, "_version_active", 0)
                if isinstance(count, int) and not isinstance(count, bool) \
                        and 1 < count <= 9999 \
                        and isinstance(active, int) \
                        and not isinstance(active, bool) \
                        and 0 <= active < count:
                    head += (
                        f" (version {active + 1} of {count} - "
                        "other versions not exported)")
                body = _clean_body(getattr(b, "_plain_text", ""))
                quote = getattr(b, "_quote_text", "")
                if isinstance(quote, str) and quote.strip():
                    body = ("> " + _clean_line(quote)[:500]
                            + "\n\n" + body)
                if getattr(b, "_has_image", False) is True:
                    body = (body + "\n[image]").strip()
                source = getattr(b, "_source_text", "")
                if isinstance(source, str) and source.strip():
                    body = (body + "\nSource: "
                            + _clean_line(source)[:500]).strip()
                if status_kind == "failed" and not body.strip():
                    status_text = getattr(b, "_status_text", "")
                    body = status_text if isinstance(
                        status_text, str) else ""
            body = _clean_body(body)
            body = _re.sub(
                r"(?m)^([ \t]{0,3}(?:>[ \t]*)?(?:[-*+][ \t]+)?)"
                r"(\*\*[^*\n]{1,80}\*\*"
                r"(?:[ \t]+\u00b7[^\n]*)?"
                r"(?:[ \t]+\([^\n]*\))?(?:[ \t]+[^\n]*)?)$",
                r"\1\\\2", body)
            body = _re.sub(
                r"(?m)^([ \t]{0,3})(#{1,6}[ \t]+"
                r"Conversation with VYUK[ \t]*)$",
                r"\1\\\2", body)
            parts.append(head)
            parts.append("")
            parts.append(body)
            parts.append("")
            exported += 1
        if not exported:
            self._notify(
                "Nothing to export yet \u2014 the conversation is empty.")
            return
        pruned = getattr(self, "_chat_pruned_count", 0)
        if isinstance(pruned, bool) or not isinstance(pruned, int) \
                or pruned < 0:
            pruned = 0
        pruned = min(pruned, 999999)
        snapshot = "\n".join(parts)
        path = HudDialog.pick_file(
            self, "Export conversation",
            "Choose where to save the conversation as a readable "
            "Markdown file \u2014 who said what, and when.",
            "Markdown files (*.md);;Text files (*.txt)", save=True,
            initial="vyuk-conversation.md")
        if not path or not isinstance(path, str):
            return
        replaced = Path(path).exists()
        tmp_path = None
        try:
            fd, tmp_path = _tempfile.mkstemp(
                dir=str(Path(path).parent), prefix=".vyuk-export-",
                suffix=".tmp")
            with _os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(snapshot)
            _os.replace(tmp_path, path)
            tmp_path = None
        except Exception as e:
            if tmp_path:
                try:
                    Path(tmp_path).unlink(missing_ok=True)
                except Exception:
                    pass
            self._notify(f"Couldn't write the file. {plain_error_text(e)}")
            return
        note = " Replaced the existing file." if replaced else ""
        if pruned > 0:
            note += (
                f" {pruned} older hidden messages were "
                "not exported.")
        self._notify(
            f"Conversation saved to "
            f"{_clean_line(Path(path).name)[:80]} - "
            f"{exported} messages from the visible "
            f"conversation.{note}")


    def _composer_recall(self, step):
        """S12 (C2): walk the sent-message history for the
        composer's Up/Down keys. Returns the line to show, or
        None to leave the keypress alone (a draft is being
        typed, or there is nothing to recall)."""
        if isinstance(step, bool) or not isinstance(step, int) \
                or step not in (-1, 1):
            return None
        hist = getattr(self, "_sent_history", None) or []
        if not isinstance(hist, (list, tuple)):
            return None
        hist = [entry for entry in hist
                if isinstance(entry, str) and entry
                and len(entry) <= 100000][-50:]
        if not hist:
            return None
        try:
            current = self.input_cmd.text()
        except Exception:
            return None
        if not isinstance(current, str):
            return None
        idx = getattr(self, "_recall_idx", None)
        if idx is None:
            if current.strip():
                return None
            idx = len(hist)
        elif isinstance(idx, bool) or not isinstance(idx, int) \
                or not 0 <= idx <= len(hist):
            self._recall_idx = None
            self._recall_shown = None
            return None
        elif not isinstance(getattr(self, "_recall_shown", None), str) \
                or current != getattr(self, "_recall_shown", None):
            self._recall_idx = None
            self._recall_shown = None
            return None
        idx = max(0, min(len(hist), idx + step))
        if idx >= len(hist):
            self._recall_idx = None
            self._recall_shown = None
            return ""
        self._recall_idx = idx
        self._recall_shown = hist[idx]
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
