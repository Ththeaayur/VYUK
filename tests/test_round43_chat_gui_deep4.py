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
    from PySide6.QtCore import QEvent, QMimeData, Qt, QUrl
    from PySide6.QtGui import QImage, QKeyEvent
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

    def _export(self, stub, out, pick=None):
        import gui.window_shell_activity as activity
        original = activity.HudDialog.pick_file
        activity.HudDialog.pick_file = staticmethod(
            pick or (lambda *a, **k: out))
        try:
            stub._export_chat()
        finally:
            activity.HudDialog.pick_file = original


class ExportTruthTests(_Base):
    def test_export_tmp_symlink_not_followed_and_snapshot(self):
        stub = self._stub()
        stub._add_bubble("VYUK", "partial", False, animate=False)
        bubble = stub._chat_bubbles()[0]
        bubble._stream_lbl = object()
        folder = tempfile.mkdtemp()
        victim = pathlib.Path(folder) / "victim.txt"
        victim.write_text("precious", encoding="utf-8")
        out = pathlib.Path(folder) / "chat.md"
        os.symlink(victim, str(out) + ".tmp")

        def pick(*args, **kwargs):
            bubble._stream_lbl = None
            bubble._plain_text = "final full"
            stub._add_bubble("You", "added later", True,
                             animate=False)
            return str(out)

        self._export(stub, str(out), pick=pick)
        self.assertEqual(victim.read_text(encoding="utf-8"),
                         "precious")
        body = out.read_text(encoding="utf-8")
        self.assertIn("still streaming - partial", body)
        self.assertIn("partial", body)
        self.assertNotIn("final full", body)
        self.assertNotIn("added later", body)

    def test_export_shape_guards(self):
        stub = self._stub()
        stub._add_bubble("VYUK", "answer", False, animate=False)
        bubble = stub._chat_bubbles()[0]
        bubble._version_count = 3
        bubble._version_active = "x"
        bubble._pinned = "false"
        stub._chat_pruned_count = True
        out = os.path.join(tempfile.mkdtemp(), "chat.md")
        self._export(stub, out)
        body = pathlib.Path(out).read_text(encoding="utf-8")
        self.assertIn("answer", body)
        self.assertNotIn("version", body)
        self.assertNotIn("pinned", body)
        self.assertNotIn("True older", stub.notes[-1])


class QueueTruthTests(_Base):
    def test_queue_without_bubble_or_text_refuses(self):
        stub = self._stub()
        stub._add_bubble_queued = lambda text: None
        stub._add_system = lambda text, **kw: stub.systems.append(text)
        self.assertFalse(stub._chat_queue_typed("invisible"))
        self.assertEqual(stub._chat_queue, [])
        self.assertFalse(stub._chat_queue_typed("   "))
        self.assertFalse(stub._chat_queue_typed(123))
        self.assertEqual(stub._chat_queue, [])

    def test_queue_flush_failure_keeps_message_queued(self):
        stub = self._stub()
        stub._chat_bulk_loading = False
        stub._add_bubble("VYUK", "speaking", False, animate=False)
        self.assertTrue(stub._chat_queue_typed("keep me"))
        stub._chat_is_mid_reply = lambda: False
        stub.worker = types.SimpleNamespace(loop=object())
        stub._show_thinking_bubble = lambda: None
        stub._add_system = lambda text, **kw: stub.systems.append(text)
        import gui.window_chat_thread as thread_mod
        original = thread_mod.live_session

        def boom(text):
            raise RuntimeError("boom")

        thread_mod.live_session = types.SimpleNamespace(
            is_connected=True, send_text=boom)
        try:
            stub._chat_queue_flush()
        finally:
            thread_mod.live_session = original
        self.assertEqual(stub._chat_queue, ["keep me"])
        self.assertEqual(stub._chat_bubbles()[-1]._status_kind,
                         "queued")
        self.assertTrue(any("still queued" in line
                            for line in stub.systems))

    def test_queue_flush_offline_names_wait_once(self):
        stub = self._stub()
        stub._chat_queue = ["waiting"]
        stub._chat_queue_ids = [None]
        stub._chat_is_mid_reply = lambda: False
        stub._add_system = lambda text, **kw: stub.systems.append(text)
        stub._chat_queue_flush()
        stub._chat_queue_flush()
        self.assertEqual(stub._chat_queue, ["waiting"])
        self.assertEqual(len(stub.systems), 1)
        self.assertIn("not connected", stub.systems[0])


class ComposerTruthTests(_Base):
    def test_recall_preserves_edited_draft_and_shapes(self):
        stub = self._stub()
        stub._sent_history = ["old one", 123, "old two"]
        stub.input_cmd.setText("")
        self.assertEqual(stub._composer_recall(-1), "old two")
        stub.input_cmd.setText("edited draft")
        self.assertIsNone(stub._composer_recall(-1))
        self.assertEqual(stub.input_cmd.text(), "edited draft")
        self.assertIsNone(stub._composer_recall("up"))
        stub._recall_idx = "x"
        self.assertIsNone(stub._composer_recall(-1))

    def test_draft_restore_does_not_stage_protected_file(self):
        stub = self._stub()
        folder = tempfile.mkdtemp()
        secret = pathlib.Path(folder) / "credentials.json"
        secret.write_text("{}", encoding="utf-8")
        normal = pathlib.Path(folder) / "notes.txt"
        normal.write_text("hi", encoding="utf-8")
        import gui.window_chat_thread as thread_mod
        original = thread_mod.qsettings_get
        thread_mod.qsettings_get = lambda key, settings=None: (
            f"see [file: {secret}] and [file: {normal}]")
        try:
            stub._chat_restore_composer_draft()
        finally:
            thread_mod.qsettings_get = original
        self.assertEqual(stub._attached_files, [str(normal)])

    def test_dictation_shapes_and_edit_guard(self):
        stub = self._stub()
        stub._dictation_mode = "false"
        stub.input_cmd.setText("draft")
        self.assertFalse(stub._chat_dictation_stage("words"))
        stub._dictation_mode = True
        self.assertFalse(stub._chat_dictation_stage(123))
        stub._editing_msg_id = 5
        self.assertFalse(stub._chat_dictation_stage("words"))
        self.assertEqual(stub.input_cmd.text(), "draft")
        stub._editing_msg_id = None
        self.assertTrue(stub._chat_dictation_stage(" words "))
        self.assertEqual(stub.input_cmd.text(), "draft words")

    def test_paste_image_with_caption_names_refusal(self):
        from gui.window_widgets_chatbits import _ComposerEdit
        composer = _ComposerEdit(self.host)
        refused = []
        composer.on_attach_refused = lambda: refused.append(1)
        mime = QMimeData()
        mime.setText("caption words")
        mime.setImageData(QImage(4, 4, QImage.Format.Format_RGB32))
        composer.insertFromMimeData(mime)
        self.assertEqual(composer.text(), "caption words")
        self.assertEqual(refused, [1])
        mime2 = QMimeData()
        mime2.setText("read this")
        mime2.setUrls([QUrl("https://example.com")])
        composer.clear()
        composer.insertFromMimeData(mime2)
        self.assertEqual(composer.text(), "read this")
        self.assertEqual(refused, [1])

    def test_enter_autorepeat_does_not_resend(self):
        from gui.window_widgets_chatbits import _ComposerEdit
        composer = _ComposerEdit(self.host)
        sent = []
        composer.on_send = lambda: sent.append(1)
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                          Qt.KeyboardModifier.NoModifier)
        composer.keyPressEvent(event)
        repeat = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                           Qt.KeyboardModifier.NoModifier, "", True, 1)
        composer.keyPressEvent(repeat)
        self.assertEqual(sent, [1])


class StreamingStateTests(_Base):
    def test_voice_state_negation_and_dictation_shape(self):
        stub = self._stub()
        stub._chat_voice_state_update("NOT SPEAKING - LISTENING")
        self.assertEqual(stub._chat_voice_state, "Listening")
        stub._dictation_mode = "false"
        stub._chat_voice_state_update("SPEAKING")
        self.assertEqual(stub._chat_voice_state, "Speaking")
        stub._chat_voice_state_update(None)
        self.assertEqual(stub._chat_voice_state, "")

    def test_mid_reply_and_send_mode_shapes(self):
        stub = self._stub()
        stub._status_raw = " speaking "
        self.assertTrue(stub._chat_is_mid_reply())
        stub._status_raw = ""
        stub._typed_send_future = types.SimpleNamespace(
            done=lambda: "false")
        self.assertEqual(stub._chat_send_mode(), "stop")

    def test_finalize_status_case_keeps_failure(self):
        stub = self._stub()
        stub._on_transcript_chunk("assistant", "words here ")
        stub._finalize_live_reply("words here", status="FAILED")
        self.assertEqual(stub._chat_bubbles()[0]._status_kind,
                         "failed")


class ClearHistoryTests(_Base):
    def test_clear_stops_before_delete(self):
        stub = self._stub()
        order = []
        import gui.window_chat_history as history_mod
        original = history_mod.memory_store
        history_mod.memory_store = types.SimpleNamespace(
            _execute=lambda query: order.append("delete"))
        stub._history_clear_armed = True
        stub._stop_live_reply = lambda: order.append("stop") or True
        stub._refresh_chip_row = lambda: None
        stub._set_hero_collapsed = lambda value: None
        stub._add_system = lambda text, **kw: order.append("system")
        stub._chat_queue = ["queued"]
        stub._chat_turn_in_flight = True
        try:
            stub._clear_chat_history()
        finally:
            history_mod.memory_store = original
        self.assertEqual(order[:2], ["stop", "delete"])
        self.assertEqual(stub._chat_queue, [])
        self.assertFalse(stub._chat_turn_in_flight)


if __name__ == "__main__":
    unittest.main()
