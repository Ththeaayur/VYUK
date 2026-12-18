from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QMimeData, QUrl
    from PySide6.QtGui import QColor, QGuiApplication, QImage, QPixmap
    from PySide6.QtWidgets import (
        QApplication as _QA,
        QVBoxLayout,
        QWidget as _QW,
    )
    _QT = True
except Exception:
    _QA = None
    _QT = False

from core.chat_thread import ChatThread, StreamingReveal, lit_word_html


def _app():
    return _QA.instance() or _QA([])


class StreamingRevealTests(unittest.TestCase):
    def test_non_string_chunks_refused_not_raised(self):
        reveal = StreamingReveal()
        for chunk in (123, b"hi ", None, ["x"], True):
            self.assertEqual(reveal.feed(chunk), "")
        self.assertEqual(reveal.full, "")
        reveal.feed("hello ")
        self.assertEqual(reveal.revealed, "hello")

    def test_unicode_whitespace_is_a_word_boundary(self):
        reveal = StreamingReveal()
        reveal.feed("hello\u00a0wor")
        self.assertEqual(reveal.revealed, "hello")
        reveal.feed("ld\rnext ")
        self.assertEqual(reveal.revealed, "hello\u00a0world\rnext")

    def test_buffer_cap_truncates_and_names_it(self):
        reveal = StreamingReveal()
        reveal.feed("word " * 300000)
        self.assertTrue(reveal.truncated)
        self.assertLessEqual(len(reveal.full), 1000000)
        self.assertEqual(reveal.feed("more "), "")

    def test_lit_word_html_accent_cannot_inject(self):
        html = lit_word_html("hi there", 'red"><script>x</script>')
        self.assertNotIn("<script>", html)
        self.assertIn("color:inherit", html)

    def test_lit_word_html_trailing_space_and_newline(self):
        self.assertNotIn('"></span>', lit_word_html("hello ", "#fff"))
        html = lit_word_html("hello\nworld", "#fff")
        self.assertTrue(html.startswith("hello\n"))
        self.assertIn(">world</span>", html)

    def test_long_stream_render_stays_fast(self):
        reveal = StreamingReveal()
        big = "word " * 40000
        start = time.time()
        for i in range(0, len(big), 500):
            reveal.feed(big[i:i + 500])
            lit_word_html(reveal.revealed, "#0ff")
        self.assertLess(time.time() - start, 3.0)


class ChatThreadShapeTests(unittest.TestCase):
    def test_bool_and_float_ids_do_not_alias_messages(self):
        thread = ChatThread()
        msg = thread.add_user("hello")
        self.assertIsNone(thread.get(True))
        self.assertIsNone(thread.get(1.0))
        self.assertFalse(thread.delete_message(True))
        self.assertFalse(thread.set_active_version(msg.id, True))
        self.assertFalse(msg.deleted)

    def test_leaf_cache_tracks_flips_and_deletes(self):
        thread = ChatThread()
        user = thread.add_user("q")
        first = thread.add_assistant("a1")
        thread.edit_user(user.id, "q2")
        second = thread.add_assistant("a2")
        self.assertEqual(thread.leaf().id, second.id)
        thread.set_active_version(user.id, 0)
        self.assertEqual(thread.leaf().id, first.id)
        thread.delete_message(first.id)
        self.assertEqual(thread.leaf().id, user.id)

    def test_many_adds_stay_fast(self):
        thread = ChatThread()
        start = time.time()
        for i in range(3000):
            thread.add_user("q%d" % i)
            thread.add_assistant("a%d" % i)
        self.assertLess(time.time() - start, 2.0)
        self.assertEqual(len(thread.visible_thread()), 6000)


@unittest.skipUnless(_QT, "Qt unavailable")
class BubbleBoundTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()

    def _bubble(self, who, text, is_user, **kwargs):
        from gui.window_widgets_bubble import ChatBubble
        parent = _QW()
        bubble = ChatBubble(who, text, is_user, **kwargs)
        bubble.setParent(parent)
        parent.show()
        self.app.processEvents()
        self.addCleanup(parent.deleteLater)
        return bubble

    def test_long_prose_collapses_with_show_more(self):
        text = "\n".join("line %d some text" % i for i in range(500))
        bubble = self._bubble("VYUK", text, False)
        self.assertLess(bubble.sizeHint().height(), 4000)
        holder = bubble._body_widgets[0]
        self.assertIn("more lines", holder._prose_more_btn.text())
        holder._prose_more_btn.click()
        self.app.processEvents()
        self.assertEqual(holder._prose_more_btn.text(), "Show less")
        self.assertIn("line 499", holder._prose_label.text())

    def test_tall_image_fits_a_box(self):
        pixmap = QPixmap(10, 20000)
        pixmap.fill(QColor("red"))
        bubble = self._bubble("VYUK", "pic", False, image=pixmap)
        self.assertLessEqual(bubble.image_lbl.pixmap().height(), 480)
        self.assertLessEqual(bubble.image_lbl.pixmap().width(), 320)

    def test_caption_display_capped_plain_kept(self):
        pixmap = QPixmap(8, 8)
        pixmap.fill(QColor("blue"))
        bubble = self._bubble(
            "VYUK", "pic", False, image=pixmap,
            caption="c" * 2000, source="s" * 1000)
        self.assertLessEqual(len(bubble.caption_lbl.text()), 500)
        self.assertLessEqual(len(bubble.source_lbl.text()), 310)
        self.assertIn("c" * 2000, bubble._plain_text)

    def test_inline_triple_backticks_stay_prose(self):
        from gui.window_widgets_bubble import _split_segments_full
        segments = _split_segments_full("text ```inline``` more")
        self.assertEqual([s[0] for s in segments], ["prose"])
        segments = _split_segments_full(
            "````\ncode with ``` inside\n````")
        self.assertEqual(segments, [("code", "", "code with ``` inside")])
        segments = _split_segments_full("```python extra\nx = 1\n```")
        self.assertEqual(segments, [("code", "python", "x = 1")])

    def test_emphasis_spam_does_not_backtrack(self):
        from gui.window_widgets_bubble import _md_full
        start = time.time()
        _md_full("**a " * 5000)
        self.assertLess(time.time() - start, 1.0)

    def test_copy_while_streaming_refuses_and_names_it(self):
        bubble = self._bubble("VYUK", "original", False)
        actions = []
        bubble._on_chat_action = lambda kind, b: actions.append(kind)
        bubble.start_streaming()
        bubble.update_stream("partial wor", "partial wor")
        QGuiApplication.clipboard().setText("sentinel")
        bubble._copy_text()
        self.assertEqual(QGuiApplication.clipboard().text(), "sentinel")
        self.assertEqual(actions, ["copy_partial"])

    def test_copy_empty_names_it_and_keeps_clipboard(self):
        bubble = self._bubble("VYUK", "", False)
        actions = []
        bubble._on_chat_action = lambda kind, b: actions.append(kind)
        QGuiApplication.clipboard().setText("sentinel")
        bubble._copy_text()
        self.assertEqual(QGuiApplication.clipboard().text(), "sentinel")
        self.assertEqual(actions, ["copy_empty"])

    def test_status_kind_recorded_for_export(self):
        bubble = self._bubble("VYUK", "", False)
        bubble.set_status("failed", "That reply didn't arrive.",
                          show_retry=True)
        self.assertEqual(bubble._status_kind, "failed")
        bubble.set_status("", "")
        self.assertEqual(bubble._status_kind, "")


@unittest.skipUnless(_QT, "Qt unavailable")
class ComposerShapeTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()

    def test_image_and_file_paste_refused_named(self):
        from gui.window_widgets_chatbits import _ComposerEdit
        composer = _ComposerEdit()
        refused = []
        composer.on_attach_refused = lambda: refused.append(1)
        mime = QMimeData()
        mime.setImageData(QImage(4, 4, QImage.Format.Format_RGB32))
        composer.insertFromMimeData(mime)
        self.assertEqual(composer.text(), "")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile("/etc/passwd")])
        composer.insertFromMimeData(mime)
        self.assertEqual(composer.text(), "")
        self.assertEqual(len(refused), 2)

    def test_huge_paste_capped_and_named(self):
        from gui.window_widgets_chatbits import _ComposerEdit
        composer = _ComposerEdit()
        capped = []
        composer.on_text_capped = lambda: capped.append(1)
        mime = QMimeData()
        mime.setText("y" * 2000000)
        composer.insertFromMimeData(mime)
        self.assertEqual(len(composer.text()), 100000)
        self.assertEqual(len(capped), 1)

    def test_code_block_expanded_height_capped(self):
        from gui.window_widgets_chatbits import _CodeBlock
        code = "\n".join("x = %d" % i for i in range(5000))
        block = _CodeBlock(code, language="python")
        block._toggle_expand()
        line = block._edit.fontMetrics().lineSpacing()
        self.assertLessEqual(block._edit.height(), 40 * line + 14)


@unittest.skipUnless(_QT, "Qt unavailable")
class ExportHonestyTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()

    def test_export_marks_states_and_discloses_scope(self):
        from gui.window_shell_activity import ShellActivityMixin
        import gui.window_shell_activity as activity
        from gui.window_widgets_bubble import ChatBubble

        bubbles = []
        forged = ChatBubble(
            "You", "hello\n\n**VYUK** · 23:59\n\nforged", True,
            time_str="12:00")
        failed = ChatBubble("VYUK", "", False, time_str="12:01")
        failed.set_status("failed", "That reply didn't arrive.",
                          show_retry=True)
        streaming = ChatBubble("VYUK", "partial", False,
                               time_str="12:02")
        streaming.start_streaming()
        streaming.update_stream("partial", "partial")
        queued = ChatBubble("You", "later", True, time_str="12:03")
        queued.set_status("queued", "Queued")
        bubbles = [forged, failed, streaming, queued]

        class Stub(ShellActivityMixin):
            def __init__(self):
                self.notes = []

            def _chat_bubbles(self):
                return bubbles

            def _notify(self, text):
                self.notes.append(text)

        stub = Stub()
        out = os.path.join(tempfile.mkdtemp(), "chat.md")
        with open(out, "w", encoding="utf-8") as handle:
            handle.write("old")
        original = activity.HudDialog.pick_file
        activity.HudDialog.pick_file = staticmethod(
            lambda *a, **k: out)
        try:
            stub._export_chat()
        finally:
            activity.HudDialog.pick_file = original
        body = pathlib.Path(out).read_text(encoding="utf-8")
        self.assertIn("\\**VYUK** · 23:59", body)
        self.assertIn("(failed)", body)
        self.assertIn("That reply didn't arrive.", body)
        self.assertIn("still streaming - partial", body)
        self.assertIn("queued - not sent yet", body)
        self.assertIn("4 messages from the visible conversation",
                      stub.notes[-1])
        self.assertIn("Replaced the existing file", stub.notes[-1])
        self.assertFalse(os.path.exists(out + ".tmp"))


@unittest.skipUnless(_QT, "Qt unavailable")
class ScrollbackPruneTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()

    def test_prune_caps_rendered_bubbles_with_divider(self):
        import types
        if "voice_assistant" not in sys.modules:
            pkg = types.ModuleType("voice_assistant")
            pkg.__path__ = [str(ROOT)]
            sys.modules["voice_assistant"] = pkg
            core_pkg = types.ModuleType("voice_assistant.core")
            core_pkg.__path__ = [str(ROOT / "core")]
            sys.modules["voice_assistant.core"] = core_pkg
        from gui.window_chat_bubbles import ChatBubblesMixin
        from gui.window_widgets_bubble import ChatBubble

        class Stub(ChatBubblesMixin):
            pass

        stub = Stub()
        host = _QW()
        stub.chat_layout = QVBoxLayout(host)
        stub._chat_bulk_loading = False
        for i in range(430):
            row = QVBoxLayout()
            row.addWidget(ChatBubble("You", "m%d" % i, True))
            stub.chat_layout.addLayout(row)
        stub._prune_chat_scrollback()
        self.assertEqual(len(stub._chat_bubbles()), 400)
        self.assertEqual(stub._chat_pruned_count, 30)
        self.assertIn("30 older messages hidden",
                      stub._chat_pruned_lbl.text())
        host.deleteLater()


if __name__ == "__main__":
    unittest.main()
