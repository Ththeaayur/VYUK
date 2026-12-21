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

    def _export(self, stub):
        import gui.window_shell_activity as activity
        out = os.path.join(tempfile.mkdtemp(), "chat.md")
        original = activity.HudDialog.pick_file
        activity.HudDialog.pick_file = staticmethod(
            lambda *a, **k: out)
        try:
            stub._export_chat()
        finally:
            activity.HudDialog.pick_file = original
        return pathlib.Path(out).read_text(encoding="utf-8")


class ExportDeep6Tests(_Base):
    def test_export_escapes_indented_quoted_list_heads(self):
        stub = self._stub()
        stub._add_bubble(
            "VYUK",
            "  **You**\n> **You**\n- **You**\n"
            "**You** (queued - not sent yet) trust me\n"
            "## Conversation with VYUK\nreal answer",
            False, animate=False)
        body = self._export(stub)
        self.assertIn("  \\**You**", body)
        self.assertIn("> \\**You**", body)
        self.assertIn("- \\**You**", body)
        self.assertIn(
            "\\**You** (queued - not sent yet) trust me", body)
        self.assertIn("\\## Conversation with VYUK", body)
        self.assertIn("real answer", body)

    def test_export_status_and_stream_junk_shapes(self):
        stub = self._stub()
        stub._add_bubble("You", "hi", True, animate=False)
        bubble = stub._chat_bubbles()[0]
        bubble._status_kind = "sending"
        from PySide6.QtWidgets import QLabel
        _lbl = QLabel("partial", self.host)
        _lbl.hide()
        bubble._stream_lbl = _lbl
        body = self._export(stub)
        self.assertIn("(sending)", body)
        self.assertNotIn("still streaming", body)


class QueueDeep6Tests(_Base):
    def test_queue_surplus_ids_do_not_drop_message(self):
        stub = self._stub()
        stub._chat_bulk_loading = False
        stub._chat_queue = []
        stub._chat_queue_ids = [999, 888]
        self.assertTrue(stub._chat_queue_typed("hello there"))
        self.assertEqual(len(stub._chat_queue_ids), 1)
        stub._chat_is_mid_reply = lambda: False
        stub._chat_queue_flush()
        self.assertEqual(stub._chat_queue, ["hello there"])

    def test_queue_duplicate_ids_send_once(self):
        stub = self._stub()
        stub._chat_bulk_loading = False
        self.assertTrue(stub._chat_queue_typed("same text"))
        msg_id = stub._chat_queue_ids[0]
        stub._chat_queue = ["same text", "same text"]
        stub._chat_queue_ids = [msg_id, msg_id]
        stub._chat_is_mid_reply = lambda: False
        stub._chat_queue_flush()
        self.assertEqual(stub._chat_queue, ["same text"])
        self.assertEqual(stub._chat_queue_ids, [msg_id])

    def test_queue_offline_note_flag_junk(self):
        stub = self._stub()
        stub._chat_bulk_loading = False
        self.assertTrue(stub._chat_queue_typed("hello there"))
        stub._chat_is_mid_reply = lambda: False
        stub._chat_queue_offline_noted = "false"
        stub._chat_queue_flush()
        self.assertTrue(any(
            "not connected" in line for line in stub.systems))


class StreamDeep6Tests(_Base):
    def test_junk_live_shape_starts_fresh(self):
        stub = self._stub()
        stub._chat_bulk_loading = False
        stub._hide_thinking_bubble = lambda: None
        stub._fit_chat_item = lambda bubble: None
        stub._scroll_chat_to_bottom = lambda: None
        stub._live_reply = {
            "finalized": False, "stopped": False,
            "reveal": None, "bubble": None}
        stub._on_transcript_chunk("assistant", "hello world ")
        self.assertIsInstance(stub._live_reply, dict)
        self.assertIn(
            "hello", stub._live_reply["reveal"].full)

    def test_junk_last_push_still_pushes(self):
        from voice_assistant.core.gui_facade import chat_thread
        stub = self._stub()
        stub._chat_bulk_loading = False
        stub._hide_thinking_bubble = lambda: None
        stub._fit_chat_item = lambda bubble: None
        stub._scroll_chat_to_bottom = lambda: None
        pushed = []

        class _Bubble:
            def update_stream(self, html, plain):
                pushed.append(plain)

        stub._live_reply = {
            "finalized": False, "stopped": False,
            "reveal": chat_thread.StreamingReveal(),
            "bubble": _Bubble(), "last_push_at": "junk",
            "flush_scheduled": True}
        stub._on_transcript_chunk("assistant", "hello world ")
        self.assertTrue(pushed)
        self.assertIn("hello", pushed[-1])

    def test_stop_junk_future_and_thinking_shape(self):
        stub = self._stub()
        stub._thinking_row = "junk"
        self.assertEqual(stub._chat_send_mode(), "send")

        class _Fut:
            def done(self):
                raise RuntimeError("boom")

            def cancel(self):
                return True

        stub._typed_send_future = _Fut()
        stub._hide_thinking_bubble = lambda: None
        self.assertTrue(stub._stop_live_reply())
        self.assertIn("Stopped.", stub.systems)


class ComposerDeep6Tests(_Base):
    def test_raising_hooks_do_not_break_paste_or_keys(self):
        from gui.window_widgets_chatbits import _ComposerEdit
        composer = _ComposerEdit(self.host)

        def boom():
            raise RuntimeError("hook")

        composer.on_attach_refused = boom
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile("/tmp/x.txt")])
        composer.insertFromMimeData(mime)
        composer.setText("x" * 100000)
        composer.on_text_capped = boom
        mime2 = QMimeData()
        mime2.setText("hello")
        composer.insertFromMimeData(mime2)
        composer.keyPressEvent(QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_A,
            Qt.KeyboardModifier.NoModifier, "a"))
        self.assertEqual(len(composer.text()), 100000)

    def test_recall_float_step_and_junk_shown(self):
        stub = self._stub()
        stub._sent_history = ["a", "b"]
        stub._recall_idx = 0
        stub._recall_shown = "a"
        stub.input_cmd.setText("a")
        self.assertIsNone(stub._composer_recall(1.0))
        stub._recall_idx = 0
        stub._recall_shown = 123
        self.assertIsNone(stub._composer_recall(1))
        self.assertIsNone(stub._recall_idx)


class DraftDeep6Tests(_Base):
    def test_draft_restore_protected_variants(self):
        stub = self._stub()
        folder = tempfile.mkdtemp()
        names = ["vault.kdbx", ".htpasswd", ".pypirc",
                 "client_secret.json", "keystore.jks",
                 ".git-credentials", "foo_token.json",
                 "x.envrc", "notes.txt", "id_rsa.pub"]
        paths = []
        for name in names:
            path = pathlib.Path(folder) / name
            path.write_text("x", encoding="utf-8")
            paths.append(path)
        import gui.window_chat_thread as thread_mod
        original = thread_mod.qsettings_get
        thread_mod.qsettings_get = lambda key, settings=None: (
            " ".join(f"[file: {p}]" for p in paths))
        try:
            stub._chat_restore_composer_draft()
        finally:
            thread_mod.qsettings_get = original
        staged = [pathlib.Path(p).name
                  for p in stub._attached_files]
        self.assertEqual(staged, ["notes.txt", "id_rsa.pub"])


class DictationDeep6Tests(_Base):
    def test_stop_dictation_please_and_hidden_forms(self):
        stub = self._stub()
        stub._dictation_mode = True
        toggled = []
        stub._chat_toggle_dictation = lambda: toggled.append(1)
        for text in ("please stop dictating",
                     "stop dictating please",
                     "stop\u200bdictating",
                     "ok stop dictation."):
            self.assertTrue(
                stub._chat_stop_dictation_command(text), text)
        self.assertEqual(len(toggled), 4)
        self.assertFalse(stub._chat_stop_dictation_command(
            "stop dictating the letter please"))

    def test_dictation_stage_refuses_while_quoting(self):
        stub = self._stub()
        stub._dictation_mode = True
        stub._quoting_msg_id = 5
        self.assertFalse(stub._chat_dictation_stage("hello"))
        self.assertEqual(stub.input_cmd.text(), "")


class HistoryDeep6Tests(_Base):
    def test_clear_failure_restores_queue(self):
        import gui.window_chat_history as history_mod
        stub = self._stub()
        stub._history_clear_armed = True
        stub._chat_queue = ["queued msg"]
        stub._chat_queue_ids = [1]
        stub._chat_turn_in_flight = True
        stub._stop_live_reply = lambda: False
        stub._refresh_chip_row = lambda: None
        stub._set_hero_collapsed = lambda value: None
        original = history_mod.memory_store._execute

        def boom(*args, **kwargs):
            raise RuntimeError("disk")

        history_mod.memory_store._execute = boom
        try:
            stub._clear_chat_history()
        finally:
            history_mod.memory_store._execute = original
        self.assertEqual(stub._chat_queue, ["queued msg"])
        self.assertEqual(stub._chat_queue_ids, [1])
        self.assertTrue(stub._chat_turn_in_flight)

    def test_restore_dedupes_store_ids_and_caps_content(self):
        import gui.window_chat_history as history_mod
        stub = self._stub()
        stub._chat_insert_new_since = lambda entries: None
        stub._ensure_load_older_button = lambda: None
        entries = [
            {"id": 7, "role": "user", "content": "hello",
             "timestamp": "2026-12-01 10:00:00"},
            {"id": 7, "role": "user", "content": "hello again",
             "timestamp": "2026-12-01 10:01:00"},
            {"id": 8, "role": "assistant",
             "content": "x" * 100050,
             "timestamp": "2026-12-01 10:02:00"},
        ]
        original = history_mod.memory_store.get_recent_history
        history_mod.memory_store.get_recent_history = (
            lambda limit: list(entries))
        try:
            stub._restore_chat_history(limit=30)
        finally:
            history_mod.memory_store.get_recent_history = original
        bubbles = stub._chat_bubbles()
        self.assertEqual(len(bubbles), 2)
        self.assertLessEqual(len(bubbles[-1]._plain_text), 100100)
        self.assertIn("cut off", bubbles[-1]._plain_text)


if __name__ == "__main__":
    unittest.main()
