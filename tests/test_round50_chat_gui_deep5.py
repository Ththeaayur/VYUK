from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

if "voice_assistant" not in sys.modules:
    _pkg = types.ModuleType("voice_assistant")
    _pkg.__path__ = [str(ROOT)]
    sys.modules["voice_assistant"] = _pkg
    _core = types.ModuleType("voice_assistant.core")
    _core.__path__ = [str(ROOT / "core")]
    sys.modules["voice_assistant.core"] = _core

try:
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import (
        QApplication as _QA,
        QScrollArea,
        QVBoxLayout,
        QWidget as _QW,
    )
    _QT = True
except Exception:
    _QA = None
    _QT = False


def _app():
    return _QA.instance() or _QA([])


@unittest.skipUnless(_QT, "Qt unavailable")
class _Base(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        self.host = _QW()
        self.addCleanup(self.host.deleteLater)
        self.host.show()

    def _stub(self):
        from gui.window_chat_bubbles import ChatBubblesMixin
        from gui.window_chat_history import ChatHistoryMixin
        from gui.window_chat_stream import ChatStreamMixin
        from gui.window_chat_thread import ChatThreadMixin
        from gui.window_shell_activity import ShellActivityMixin
        from gui.window_widgets_chatbits import _ComposerEdit

        class Stub(ChatBubblesMixin, ChatHistoryMixin,
                   ChatStreamMixin, ChatThreadMixin,
                   ShellActivityMixin):
            pass

        stub = Stub()
        stub.chat_scroll = QScrollArea(self.host)
        stub.chat_scroll.resize(800, 600)
        stub.chat_layout = QVBoxLayout(_QW(self.host))
        stub.input_cmd = _ComposerEdit(self.host)
        stub.notes = []
        stub.systems = []
        stub._notify = lambda text: stub.notes.append(text)
        stub._add_system = lambda text, **kw: stub.systems.append(text)
        stub.worker = None
        stub._chat_bulk_loading = True
        stub._chat_near_bottom = True
        stub._mark_chat_has_messages = lambda: None
        stub._sync_send_button = lambda: None
        stub._refresh_chip_row = lambda: None
        stub._refresh_chat_header = lambda: None
        stub._animate_enabled = lambda: False
        stub._suppress_user_echo = lambda text: None
        stub._note_self_sent = lambda text: None
        stub.settings = None
        return stub

    def _export(self, stub, out):
        import gui.window_shell_activity as activity
        original = activity.HudDialog.pick_file
        activity.HudDialog.pick_file = staticmethod(
            lambda *a, **k: out)
        try:
            stub._export_chat()
        finally:
            activity.HudDialog.pick_file = original


class ExportDeep5Tests(_Base):
    def test_export_escapes_suffixed_heads_and_heading(self):
        stub = self._stub()
        stub._add_bubble(
            "VYUK",
            "**You** (pinned)\n**You** (queued - not sent yet)\n"
            "# Conversation with VYUK\nreal answer",
            False, animate=False)
        out = os.path.join(tempfile.mkdtemp(), "chat.md")
        self._export(stub, out)
        body = pathlib.Path(out).read_text(encoding="utf-8")
        self.assertIn("\\**You** (pinned)", body)
        self.assertIn("\\**You** (queued - not sent yet)", body)
        self.assertIn("\\# Conversation with VYUK", body)
        self.assertIn("real answer", body)

    def test_export_strips_hidden_and_surrogates(self):
        stub = self._stub()
        stub._add_bubble(
            "VYUK", "safe\u202eevil\ud800 text", False,
            animate=False)
        stub._chat_pruned_count = 10 ** 20
        out = os.path.join(tempfile.mkdtemp(), "chat.md")
        self._export(stub, out)
        body = pathlib.Path(out).read_text(encoding="utf-8")
        self.assertNotIn("\u202e", body)
        self.assertIn("safe evil text", body)
        self.assertIn("999999 older hidden", stub.notes[-1])
        self.assertNotIn(str(10 ** 20), stub.notes[-1])


class QueueDeep5Tests(_Base):
    def test_queue_ids_junk_does_not_orphan_bubble(self):
        stub = self._stub()
        stub._chat_queue_ids = "junk"
        self.assertTrue(stub._chat_queue_typed("hello there"))
        self.assertEqual(stub._chat_queue, ["hello there"])
        self.assertEqual(len(stub._chat_queue_ids), 1)
        stub._chat_queue = "junk"
        stub._chat_queue_flush()
        stub._chat_queue = [123, None, ""]
        stub._chat_queue_ids = "junk"
        stub._chat_queue_flush()
        self.assertEqual(stub._chat_queue, [])

    def test_queue_flush_deleted_run_and_false_in_flight(self):
        stub = self._stub()
        stub._chat_bulk_loading = False
        for i in range(3):
            self.assertTrue(stub._chat_queue_typed(f"msg {i}"))
        thread = stub._chat_thread()
        for msg_id in list(stub._chat_queue_ids):
            thread.delete_message(msg_id)
        stub._chat_turn_in_flight = "false"
        stub._chat_is_mid_reply = lambda: False
        stub._chat_queue_flush()
        self.assertEqual(stub._chat_queue, [])


class StreamDeep5Tests(_Base):
    def test_live_junk_shapes_do_not_lose_chunks(self):
        stub = self._stub()
        stub._chat_bulk_loading = False
        stub._hide_thinking_bubble = lambda: None
        stub._fit_chat_item = lambda bubble: None
        stub._scroll_chat_to_bottom = lambda: None
        stub._live_reply = "junk"
        stub._on_transcript_chunk(" Assistant ", "hello ")
        self.assertIsInstance(stub._live_reply, dict)
        stub._live_reply["stopped"] = "false"
        stub._live_reply["finalized"] = "false"
        stub._on_transcript_chunk("assistant", "world")
        self.assertIn("world", stub._live_reply["reveal"].full)
        stub._chat_set_streaming("false")
        self.assertFalse(stub._chat_quiet_streaming)

    def test_version_notes_and_generation_shapes(self):
        stub = self._stub()
        stub._chat_version_notes = "junk"
        self.assertEqual(stub._chat_version_note(1, 0), "")
        stub._note_chat_version(1, 0, "Edited\n\u202enow")
        self.assertEqual(stub._chat_version_note(1, 0),
                         "Edited now")
        self.assertEqual(stub._chat_version_note(True, 0), "")
        stub._chat_turn_generation = "x"
        stub._chat_note_send("hi")
        self.assertEqual(stub._chat_send_generation, 1)
        stub._chat_stopped_generation = True
        self.assertFalse(stub._chat_drop_stopped_arrival())
        stub._chat_stopped_generation = 1
        self.assertTrue(stub._chat_drop_stopped_arrival())

    def test_bubble_for_bool_id_does_not_alias(self):
        stub = self._stub()
        stub._add_bubble("You", "one", True, animate=False)
        bubble = stub._chat_bubbles()[0]
        self.assertIsNone(stub._chat_bubble_for(True))
        self.assertIs(
            stub._chat_bubble_for(bubble._chat_msg_id), bubble)


class ConversationsDeep5Tests(_Base):
    def _dialog(self, days, on_open=None):
        from gui.window_chat_conversations import (
            ConversationsDialog)
        return ConversationsDialog(
            self.host, days, on_open or (lambda rows: None))

    def test_day_key_and_history_date_shapes(self):
        from gui.window_chat_conversations import _day_key
        from gui.window_chat_history import ChatHistoryMixin
        for entry in ("junk", ["x"], {"timestamp": 123},
                      {"timestamp": "9999-12-31T23:00:00-05:00"},
                      {"timestamp": "0001-01-01T00:00:00+05:00"}):
            self.assertIsNone(_day_key(entry))
            self.assertIsNone(
                ChatHistoryMixin._history_entry_date(entry))
            self.assertIsNone(
                ChatHistoryMixin._history_entry_time(entry))
        good = {"timestamp": "2026-12-01 10:00:00"}
        self.assertIsNotNone(_day_key(good))

    def test_conversations_junk_days_render(self):
        dlg = self._dialog([
            "junk",
            {"label": 123, "title": 456, "count": "x",
             "rows": "abc"},
            {"label": "Tue\u202e", "title": "hi\u202ethere",
             "count": -5,
             "rows": [{"id": 1,
                       "timestamp": "2026-12-01 10:00:00"},
                      "junk"]},
        ])
        self.assertEqual(dlg._list.count(), 2)
        for i in range(dlg._list.count()):
            self.assertNotIn("\u202e", dlg._list.item(i).text())
            self.assertNotIn("\u202e", dlg._list.item(i).toolTip())

    def test_selected_data_and_delete_armed_shapes(self):
        dlg = self._dialog([
            {"label": "A", "title": "a", "count": 1,
             "rows": [{"id": 1,
                       "timestamp": "2026-12-01 10:00:00"}]},
            {"label": "B", "title": "b", "count": 1,
             "rows": [{"id": 2,
                       "timestamp": "2026-12-02 10:00:00"}]},
        ])
        dlg._list.setCurrentRow(0)
        for junk in (-1, True, 1.5, "0", 99):
            dlg._list.item(0).setData(Qt.ItemDataRole.UserRole, junk)
            self.assertIsNone(dlg._selected_day())
        dlg._list.item(0).setData(Qt.ItemDataRole.UserRole, 0)
        dlg._delete_armed = "false"
        dlg._delete_selected()
        self.assertEqual(len(dlg._days), 2)
        self.assertTrue(dlg._delete_armed)

    def test_delete_without_ids_and_open_failure_named(self):
        dlg = self._dialog([
            {"label": "A", "title": "a", "count": 1,
             "rows": [{"timestamp": "2026-12-01 10:00:00"}]},
        ])
        dlg._list.setCurrentRow(0)
        dlg._delete_selected()
        dlg._delete_selected()
        self.assertEqual(len(dlg._days), 1)
        self.assertIn("Delete failed", dlg._delete_btn.text())

        def boom(rows):
            raise RuntimeError("nope")

        dlg2 = self._dialog([
            {"label": "A", "title": "a", "count": 1,
             "rows": [{"id": 1,
                       "timestamp": "2026-12-01 10:00:00"}]},
        ], on_open=boom)
        dlg2._list.setCurrentRow(0)
        dlg2._open_selected()
        self.assertIn("could not be opened", dlg2._hint.text())
        self.assertEqual(dlg2.result(), 0)


class ComposerDeep5Tests(_Base):
    def test_modifier_enter_does_not_send(self):
        from gui.window_widgets_chatbits import _ComposerEdit
        composer = _ComposerEdit(self.host)
        sent = []
        composer.on_send = lambda: sent.append(1)
        for mods in (Qt.KeyboardModifier.ControlModifier,
                     Qt.KeyboardModifier.AltModifier,
                     Qt.KeyboardModifier.MetaModifier):
            composer.keyPressEvent(QKeyEvent(
                QEvent.Type.KeyPress, Qt.Key.Key_Return, mods))
        self.assertEqual(sent, [])
        composer.keyPressEvent(QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Return,
            Qt.KeyboardModifier.NoModifier))
        self.assertEqual(sent, [1])

    def test_recall_junk_and_raising_hooks_keep_draft(self):
        from gui.window_widgets_chatbits import _ComposerEdit
        composer = _ComposerEdit(self.host)
        composer.setText("my draft")
        composer.on_recall = lambda step: 123
        composer.keyPressEvent(QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Up,
            Qt.KeyboardModifier.NoModifier))
        self.assertEqual(composer.text(), "my draft")

        def boom(step):
            raise RuntimeError("boom")

        composer.on_recall = boom
        composer.keyPressEvent(QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Up,
            Qt.KeyboardModifier.NoModifier))
        self.assertEqual(composer.text(), "my draft")
        composer.on_send = boom
        composer.keyPressEvent(QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Return,
            Qt.KeyboardModifier.NoModifier))

    def test_draft_restore_protected_variants(self):
        stub = self._stub()
        folder = tempfile.mkdtemp()
        names = ["secrets.json", ".env.local", "auth.json",
                 "key.pem", "notes.txt"]
        paths = []
        for name in names:
            path = pathlib.Path(folder) / name
            path.write_text("x", encoding="utf-8")
            paths.append(path)
        stub._attached_files = ["/already/here.txt"]
        import gui.window_chat_thread as thread_mod
        original = thread_mod.qsettings_get
        thread_mod.qsettings_get = lambda key, settings=None: (
            " ".join(f"[file: {p}]" for p in paths))
        try:
            stub._chat_restore_composer_draft()
        finally:
            thread_mod.qsettings_get = original
        self.assertEqual(
            stub._attached_files,
            ["/already/here.txt", str(paths[-1])])


class HistoryDeep5Tests(_Base):
    def test_load_older_junk_shapes(self):
        stub = self._stub()
        stub._live_reply = "junk"
        stub._chat_queue = "junk"
        stub._chat_turn_in_flight = "false"
        stub._chat_history_limit = -100
        cleared = []
        stub._clear_chat_view = lambda: cleared.append(1)
        restored = []
        stub._restore_chat_history = (
            lambda limit=30: restored.append(limit))
        stub._chat_load_older()
        self.assertEqual(restored, [60])
        stub._chat_history_has_older = "false"
        stub._btn_load_older = None
        stub._ensure_load_older_button()
        self.assertIsNone(stub._btn_load_older)


class EditDeep5Tests(_Base):
    def test_flip_delta_and_pin_shapes(self):
        stub = self._stub()
        stub._add_bubble("You", "one", True, animate=False)
        bubble = stub._chat_bubbles()[0]
        thread = stub._chat_thread()
        thread.add_version(bubble._chat_msg_id, "two")
        active = thread.get(bubble._chat_msg_id).active
        for junk in (0, 2, True, 1.0, "1"):
            stub._flip_version(bubble._chat_msg_id, junk)
            self.assertEqual(
                thread.get(bubble._chat_msg_id).active, active)
        stub._toggle_pin(bubble._chat_msg_id, "false")
        self.assertFalse(thread.get(bubble._chat_msg_id).pinned)
        stub._toggle_pin(bubble._chat_msg_id, True)
        self.assertTrue(thread.get(bubble._chat_msg_id).pinned)


if __name__ == "__main__":
    unittest.main()
