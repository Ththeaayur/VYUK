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
    from PySide6.QtCore import QMimeData, QUrl
    from PySide6.QtGui import QGuiApplication, QImage, QPixmap
    from PySide6.QtWidgets import (
        QApplication as _QA,
        QHBoxLayout,
        QLabel,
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

    def _bubble(self, who, text, is_user, **kwargs):
        from gui.window_widgets_bubble import ChatBubble
        bubble = ChatBubble(who, text, is_user, **kwargs)
        bubble.setParent(self.host)
        self.host.show()
        self.app.processEvents()
        return bubble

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
        from PySide6.QtWidgets import QScrollArea
        stub.chat_scroll = QScrollArea(self.host)
        stub.chat_scroll.resize(800, 600)
        stub.chat_layout = QVBoxLayout(self.host)
        stub.input_cmd = _ComposerEdit(self.host)
        stub.notes = []
        stub.systems = []
        stub._notify = lambda text: stub.notes.append(text)
        stub.worker = None
        stub._chat_bulk_loading = True
        stub._chat_near_bottom = True
        stub._mark_chat_has_messages = lambda: None
        stub._sync_send_button = lambda: None
        stub._refresh_chip_row = lambda: None
        stub._chat_voice_state_update = lambda status: None
        stub._refresh_chat_header = lambda: None
        stub._animate_enabled = lambda: False
        stub._suppress_user_echo = lambda text: None
        stub._note_self_sent = lambda text: None
        stub.settings = None
        return stub


class CopyTruthTests(_Base):
    def test_stopped_copy_carries_marker_and_source(self):
        bubble = self._bubble(
            "VYUK", "half an answer", False,
            image=QPixmap(4, 4), caption="a diagram",
            source="notes.pdf page 2")
        bubble.set_quote("what does this show")
        bubble.set_status("stopped", "Stopped", show_retry=True)
        bubble._copy_text()
        copied = QGuiApplication.clipboard().text()
        self.assertIn("half an answer", copied)
        self.assertIn("[image]", copied)
        self.assertIn("Source: notes.pdf page 2", copied)
        self.assertIn("what does this show", copied)
        self.assertIn("stopped", copied.lower())

    def test_whitespace_only_copy_is_empty(self):
        bubble = self._bubble("VYUK", "   \n  ", False)
        actions = []
        bubble._on_chat_action = lambda kind, b: actions.append(kind)
        QGuiApplication.clipboard().setText("sentinel")
        bubble._copy_text()
        self.assertEqual(QGuiApplication.clipboard().text(), "sentinel")
        self.assertEqual(actions, ["copy_empty"])

    def test_failed_empty_copy_carries_failure(self):
        bubble = self._bubble("VYUK", "", False)
        bubble.set_status("failed", "That reply didn't arrive.",
                          show_retry=True)
        bubble._copy_text()
        self.assertIn("didn't arrive",
                      QGuiApplication.clipboard().text())


class StreamingTruthTests(_Base):
    def test_non_string_chunk_starts_no_bubble(self):
        stub = self._stub()
        stub._on_transcript_chunk("assistant", 123)
        stub._on_transcript_chunk("assistant", b"hi")
        self.assertEqual(stub._chat_bubbles(), [])
        self.assertFalse(getattr(stub, "_chat_quiet_streaming", False))

    def test_empty_final_keeps_streamed_words_marked(self):
        stub = self._stub()
        stub._on_transcript_chunk("assistant", "real words here ")
        stub._finalize_live_reply("")
        bubbles = stub._chat_bubbles()
        self.assertEqual(len(bubbles), 1)
        self.assertIn("real words", bubbles[0]._plain_text)
        self.assertEqual(bubbles[0]._status_kind, "stopped")
        self.assertIsNone(stub._live_reply)

    def test_non_string_final_keeps_streamed_words(self):
        stub = self._stub()
        stub._on_transcript_chunk("assistant", "kept words ")
        stub._finalize_live_reply(None)
        self.assertIn("kept words",
                      stub._chat_bubbles()[0]._plain_text)
        self.assertIsNone(stub._live_reply)

    def test_regenerate_stream_does_not_present_old_text(self):
        bubble = self._bubble("VYUK", "old answer", False)
        bubble.start_streaming()
        self.assertEqual(bubble._plain_text, "")


class QueueEditTests(_Base):
    def test_deleted_queued_message_never_sends(self):
        stub = self._stub()
        stub._chat_bulk_loading = False
        sent = []
        stub._add_bubble("VYUK", "speaking", False, animate=False)
        self.assertTrue(stub._chat_queue_typed("delete me"))
        queued = stub._chat_bubbles()[-1]
        stub._delete_message(queued._chat_msg_id)
        stub._chat_is_mid_reply = lambda: False
        stub.worker = types.SimpleNamespace(loop=object())
        import gui.window_chat_thread as thread_mod
        original = thread_mod.live_session
        thread_mod.live_session = types.SimpleNamespace(
            is_connected=True,
            send_text=lambda text: sent.append(text))
        original_run = thread_mod.asyncio.run_coroutine_threadsafe
        thread_mod.asyncio.run_coroutine_threadsafe = (
            lambda coro, loop: types.SimpleNamespace(
                add_done_callback=lambda cb: None))
        stub._suppress_user_echo = lambda text: None
        stub._note_self_sent = lambda text: None
        stub._show_thinking_bubble = lambda: None
        try:
            stub._chat_queue_flush()
        finally:
            thread_mod.live_session = original
            thread_mod.asyncio.run_coroutine_threadsafe = original_run
        self.assertEqual(sent, [])
        self.assertEqual(stub._chat_queue, [])

    def test_edit_preserves_unsent_draft_on_cancel(self):
        stub = self._stub()
        stub._add_bubble("You", "old question", True, animate=False)
        msg_id = stub._chat_bubbles()[0]._chat_msg_id
        stub.input_cmd.setText("half typed draft")
        stub._edit_message(msg_id)
        self.assertEqual(stub.input_cmd.text(), "old question")
        stub._cancel_composer_context()
        self.assertEqual(stub.input_cmd.text(), "half typed draft")

    def test_edit_commit_offline_names_no_new_answer(self):
        stub = self._stub()
        stub._add_bubble("You", "old question", True, animate=False)
        msg_id = stub._chat_bubbles()[0]._chat_msg_id
        stub._edit_message(msg_id)
        stub.input_cmd.setText("new question")
        stub._add_system = lambda text, **kw: stub.systems.append(text)
        self.assertTrue(stub._commit_edit())
        joined = " ".join(stub.systems + stub.notes)
        self.assertIn("not connected", joined.lower())

    def test_edit_commit_mid_reply_refuses_and_keeps_edit(self):
        stub = self._stub()
        stub._add_bubble("You", "old question", True, animate=False)
        msg_id = stub._chat_bubbles()[0]._chat_msg_id
        stub._edit_message(msg_id)
        stub.input_cmd.setText("new question")
        stub._live_reply = {"finalized": False}
        stub._add_system = lambda text, **kw: stub.systems.append(text)
        self.assertTrue(stub._commit_edit())
        self.assertEqual(stub.input_cmd.text(), "new question")
        self.assertEqual(stub._editing_msg_id, msg_id)
        node = stub._chat_thread().get(msg_id)
        self.assertEqual(node.text, "old question")


class ScrollbackExportTests(_Base):
    def test_prune_bounds_cards_and_system_lines(self):
        stub = self._stub()
        stub._chat_bulk_loading = False
        for i in range(430):
            if i % 2:
                stub._add_result_card("title %d" % i, "body")
            else:
                stub._add_system("line %d" % i)
        stub._prune_chat_scrollback()
        rows = 0
        for i in range(stub.chat_layout.count()):
            item = stub.chat_layout.itemAt(i)
            if item is not None and item.layout() is not None:
                rows += 1
        self.assertLessEqual(rows, 401)
        self.assertGreater(stub._chat_pruned_count, 0)

    def test_clear_view_resets_pruned_state(self):
        stub = self._stub()
        stub._chat_pruned_count = 30
        stub._chat_pruned_lbl = QLabel("30 older")
        stub.chat_layout.addWidget(stub._chat_pruned_lbl)
        stub._find_matches = [("bubble", object())]
        stub._clear_chat_view()
        self.assertEqual(stub._chat_pruned_count, 0)
        self.assertIsNone(stub._chat_pruned_lbl)
        self.assertEqual(stub._find_matches, [])

    def test_export_includes_cards_system_source_and_versions(self):
        stub = self._stub()
        stub._add_bubble("You", "question", True, animate=False,
                         time_str="12:00")
        stub._add_result_card("Weather", "Sunny all day",
                              tool_name="weather",
                              answer="Done - sunny")
        stub._add_system("Suggestions off.")
        bubble = self._bubble(
            "VYUK", "answer", False, time_str="12:01",
            image=QPixmap(4, 4), caption="chart",
            source="data.csv")
        bubble.set_versions(3, 1, "Regenerated")
        bubble.set_pinned_state(True)
        row = QHBoxLayout()
        row.addWidget(bubble)
        stub.chat_layout.addLayout(row)
        stub._chat_pruned_count = 7
        out = os.path.join(tempfile.mkdtemp(), "chat.md")
        import gui.window_shell_activity as activity
        original = activity.HudDialog.pick_file
        activity.HudDialog.pick_file = staticmethod(
            lambda *a, **k: out)
        try:
            stub._export_chat()
        finally:
            activity.HudDialog.pick_file = original
        body = pathlib.Path(out).read_text(encoding="utf-8")
        self.assertIn("Sunny all day", body)
        self.assertIn("Suggestions off.", body)
        self.assertIn("Source: data.csv", body)
        self.assertIn("version 2 of 3", body)
        self.assertIn("pinned", body.lower())
        self.assertIn("7 older hidden", stub.notes[-1])


class ComposerTruthTests(_Base):
    def test_paste_text_with_url_keeps_text(self):
        from gui.window_widgets_chatbits import _ComposerEdit
        composer = _ComposerEdit()
        mime = QMimeData()
        mime.setText("read this link")
        mime.setUrls([QUrl("https://example.com")])
        composer.insertFromMimeData(mime)
        self.assertEqual(composer.text(), "read this link")

    def test_stage_file_respects_composer_cap(self):
        from gui.window_shell_assistant import ShellAssistantMixin

        class Stub(ShellAssistantMixin):
            pass

        stub = Stub()
        from gui.window_widgets_chatbits import _ComposerEdit
        stub.input_cmd = _ComposerEdit(self.host)
        stub.input_cmd.setText("x" * 99990)
        stub.notes = []
        stub._notify = lambda text: stub.notes.append(text)
        stub._attached_files = []
        stub._refresh_attach_row = lambda: None
        path = os.path.join(tempfile.mkdtemp(), "a.txt")
        pathlib.Path(path).write_text("hi", encoding="utf-8")
        stub._chat_stage_file(path)
        self.assertEqual(stub._attached_files, [])
        self.assertTrue(stub.notes)

    def test_stage_file_duplicate_path_refused(self):
        from gui.window_shell_assistant import ShellAssistantMixin

        class Stub(ShellAssistantMixin):
            pass

        stub = Stub()
        from gui.window_widgets_chatbits import _ComposerEdit
        stub.input_cmd = _ComposerEdit(self.host)
        stub.notes = []
        stub._notify = lambda text: stub.notes.append(text)
        stub._attached_files = []
        stub._refresh_attach_row = lambda: None
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "Report.txt")
        pathlib.Path(path).write_text("hi", encoding="utf-8")
        stub._chat_stage_file(path)
        stub._chat_stage_file(
            os.path.join(folder, ".", "Report.txt"))
        self.assertEqual(len(stub._attached_files), 1)


class FindHistoryShapeTests(_Base):
    def test_find_survives_bad_store_rows_and_finds_cards(self):
        stub = self._stub()
        stub._add_result_card("Report", "quarterly zebra numbers")
        stub.find_count = QLabel()
        stub.chat_scroll = types.SimpleNamespace(
            ensureWidgetVisible=lambda *a: None)
        stub._glow_bubble = lambda widget: None
        import gui.window_chat_bubbles as bubbles_mod
        original = bubbles_mod.memory_store
        bubbles_mod.memory_store = types.SimpleNamespace(
            search_history=lambda q, n: [
                "junk", None, {"id": "x"}, {"id": True}])
        try:
            stub._chat_find_reset("zebra")
        finally:
            bubbles_mod.memory_store = original
        self.assertEqual(stub.find_count.text(), "1 of 1")

    def test_history_restore_skips_bad_entries(self):
        stub = self._stub()
        stub._chat_bulk_loading = False
        import gui.window_chat_history as history_mod
        original = history_mod.memory_store
        history_mod.memory_store = types.SimpleNamespace(
            get_recent_history=lambda limit: [
                "junk",
                {"role": "User", "content": "hello there",
                 "id": 1, "timestamp": "2026-12-18 10:00:00"},
                {"role": "assistant", "content": 123, "id": 2},
                {"role": "assistant", "content": "hi back",
                 "id": 3, "timestamp": "2026-12-18 10:01:00"},
            ])
        stub._chat_insert_new_since = lambda entries: None
        stub._ensure_load_older_button = lambda: None
        stub.chat_scroll = types.SimpleNamespace(
            verticalScrollBar=lambda: types.SimpleNamespace(
                maximum=lambda: 0, setValue=lambda v: None))
        try:
            stub._restore_chat_history(limit=30)
        finally:
            history_mod.memory_store = original
        texts = [b._plain_text for b in stub._chat_bubbles()]
        self.assertEqual(texts, ["hello there", "hi back"])


if __name__ == "__main__":
    unittest.main()
