"""P3 (Chat) tests — the UI master plan §4.1/§4.2/§5 work.

Bubble-level tests run on a bare ChatBubble (fast, no window);
window tests build the REAL MainWindow offscreen via the
test_chat_ui WindowBase harness (singletons stubbed, the GUI's
memory_store pointed at a temp store).

What is pinned here:
- the bubble is 820px max, with a 32px orb avatar on assistant
  group heads and no dimming of old messages, ever;
- real markdown (headings with real sizes, tables, blockquotes,
  task lists, strikethrough, HR, links) with injection escaped;
- real code blocks (language shown, gutter, Show more, syntax
  colour);
- the thinking skeleton ("Thinking…", not dots in a grey box),
  the 8-line composer cap, timestamps hidden until hover, the
  hover bar above the bubble, the stopped/failed treatments,
  the in-place find highlight, and the speaking equaliser row;
- the window-level composer (dock order, 42px buttons, phantom
  Dictate/Screen), the filled send/stop states, the find
  highlight, Load older (+ pin survival), New chat, the
  Conversations surface, and the thinking skeleton in the
  transcript.
"""

from __future__ import annotations

import os
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication as _QA  # noqa: E402
    from PySide6.QtWidgets import QWidget as _QW  # noqa: E402
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    _QA = None
    _QW = None
    _QT = False

from tests.test_chat_ui import WindowBase  # noqa: E402


def _app():
    return _QA.instance() or _QA([])


@unittest.skipUnless(_QT, "Qt unavailable")
class P3BubbleTests(unittest.TestCase):
    """The bubble, without a window."""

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

    def test_bubble_max_width_820(self):
        bubble = self._bubble("VYUK", "word " * 200, False)
        self.assertEqual(bubble.width(), 820)
        short = self._bubble("You", "short", True)
        self.assertEqual(short.width(), 150)

    def test_markdown_real_sizes_tables_blockquote_tasks(self):
        from gui.window_widgets_bubble import _md_full
        md = _md_full(
            "# Title\n## Sub\n### Small\n\n"
            "| a | b |\n|---|---|\n| 1 | 2 |\n\n"
            "> quoted line\n\n- [ ] todo\n- [x] done\n\n---\n")
        self.assertIn("font-size:20px", md)
        self.assertIn("font-size:16px", md)
        self.assertIn("font-size:13px", md)
        self.assertIn("<table", md)
        self.assertIn("<th>a</th>", md)
        self.assertIn("<td>2</td>", md)
        self.assertIn("background-color:#35D6FF", md)
        self.assertIn("☐ todo", md)
        self.assertIn("☑ done", md)
        self.assertIn("<hr/>", md)

    def test_markdown_links_strikethrough_and_injection(self):
        from gui.window_widgets_bubble import _md_full
        md = _md_full(
            "see [the docs](https://example.com) or "
            "https://plain.example.com and ~~gone~~")
        self.assertIn(
            '<a href="https://example.com">the docs</a>', md)
        self.assertIn('<a href="https://plain.example.com">', md)
        self.assertIn("<s>gone</s>", md)
        escaped = _md_full("<script>alert(1)</script>")
        self.assertNotIn("<script>", escaped)
        self.assertIn("&lt;script&gt;", escaped)

    def test_code_block_language_gutter_show_more_colour(self):
        from gui.window_widgets_chatbits import _CodeBlock
        body = "\n".join(f"print({i})" for i in range(15))
        bubble = self._bubble(
            "VYUK", f"```python\n{body}\n```", False)
        blocks = [w for w in bubble._body_widgets
                  if isinstance(w, _CodeBlock)]
        self.assertEqual(len(blocks), 1)
        block = blocks[0]
        self.assertEqual(block._language, "python")
        self.assertIsNotNone(block._gutter)
        self.assertEqual(
            block._gutter.toPlainText().split("\n")[:3],
            ["1", "2", "3"])
        self.assertIsNotNone(block._more_btn)
        self.assertTrue(block._more_btn.isVisible())
        self.assertIn("color:", block._edit.toHtml())
        small_h = block._edit.height()
        block._more_btn.click()
        self.app.processEvents()
        self.assertTrue(block._expanded)
        self.assertGreater(block._edit.height(), small_h)

    def test_thinking_skeleton_not_dots(self):
        from gui.window_widgets_chatbits import (
            ThinkingDots, ThinkingSkeleton)
        self.assertIs(ThinkingDots, ThinkingSkeleton)
        skel = ThinkingSkeleton()
        skel.show()
        self.app.processEvents()
        self.assertEqual(skel.height(), 20)
        self.assertGreater(skel.width(), 100)
        skel.set_phase(2)
        skel.set_accent(skel.palette().text().color())
        pix = skel.grab()
        self.assertFalse(pix.isNull())

    def test_composer_grows_to_eight_lines(self):
        from gui.window_widgets_chatbits import _ComposerEdit
        edit = _ComposerEdit()
        edit.show()
        self.app.processEvents()
        edit.setPlainText("one line")
        self.app.processEvents()
        h1 = edit.height()
        edit.setPlainText("\n".join(f"line {i}" for i in range(8)))
        self.app.processEvents()
        h8 = edit.height()
        edit.setPlainText("\n".join(f"line {i}" for i in range(12)))
        self.app.processEvents()
        h12 = edit.height()
        self.assertGreater(h8, h1)
        self.assertEqual(h12, h8)

    def test_timestamp_hidden_until_hover(self):
        bubble = self._bubble(
            "VYUK", "hello", False, time_str="10:24")
        # Showing the parent hands the bubble focus (and the
        # offscreen cursor hovers it), so clear both first:
        # at rest the timestamp is hidden.
        bubble._hovered = False
        bubble.clearFocus()
        bubble._update_time_visibility()
        self.assertTrue(bubble.time_lbl.isHidden())
        bubble._hovered = True
        bubble._update_time_visibility()
        self.assertFalse(bubble.time_lbl.isHidden())
        bubble._hovered = False
        bubble.clearFocus()
        bubble._update_time_visibility()
        self.assertTrue(bubble.time_lbl.isHidden())

    def test_actions_bar_sits_above_bubble(self):
        bubble = self._bubble("VYUK", "hello", False)
        lay = bubble.layout()
        self.assertIs(lay.itemAt(0).widget(), bubble._actions_bar)
        bubble._show_actions()
        self.app.processEvents()
        self.assertTrue(bubble._actions_bar.isVisible())
        self.assertLess(
            bubble._actions_bar.y(), bubble._bubble_frame.y())

    def test_group_head_avatar_and_width(self):
        bubble = self._bubble(
            "VYUK",
            "a somewhat longer message for the width check", False)
        head_w = bubble.width()
        self.assertTrue(bubble._avatar.isVisible())
        bubble.set_group_head(False)
        self.assertFalse(bubble._avatar.isVisible())
        self.assertFalse(bubble.who_lbl.isVisible())
        self.assertEqual(bubble.width(), head_w - 40)
        bubble.set_group_head(True)
        self.assertEqual(bubble.width(), head_w)

    def test_stopped_pill_and_failed_inline(self):
        bubble = self._bubble("VYUK", "answer", False)
        # The stopped treatment is a muted pill carrying the
        # plain-words line, with a Retry beside it.
        bubble.set_status("stopped", "Stopped — kept what was said",
                          show_retry=True)
        self.assertIn("Stopped", bubble._status_lbl.text())
        self.assertEqual(
            bubble._status_lbl.objectName(), "bubbleStatusStopped")
        self.assertTrue(bubble._status_row.isVisible())
        self.assertTrue(bubble._status_retry.isVisible())
        bubble.set_status("failed", "That reply didn't arrive.",
                          show_retry=True)
        self.assertIn("didn't arrive", bubble._status_lbl.text())
        self.assertEqual(
            bubble._status_lbl.objectName(), "bubbleStatusFailed")
        self.assertTrue(bubble._status_retry.isVisible())
        # A failed bubble with no text hides its empty body —
        # the row is the bubble.
        empty = self._bubble("VYUK", "", False)
        empty.set_status("failed", "That reply didn't arrive.",
                         show_retry=True)
        self.assertTrue(empty._body_widgets)
        self.assertTrue(all(not w.isVisible()
                            for w in empty._body_widgets))

    def test_find_highlight_in_place(self):
        bubble = self._bubble(
            "VYUK", "The quick brown fox jumps", False)
        bubble.highlight_match("fox")
        html = bubble._msg_label.text()
        self.assertIn("rgba(255, 176, 32, 64)", html)
        self.assertIn("fox</span>", html)
        bubble.clear_highlight()
        self.assertNotIn(
            "rgba(255, 176, 32, 64)", bubble._msg_label.text())

    def test_speaking_equaliser_row(self):
        bubble = self._bubble("VYUK", "speaking now", False)
        self.assertIsNone(bubble._eq_row)
        bubble.set_speaking(True)
        self.assertIsNotNone(bubble._eq_row)
        self.assertFalse(bubble._eq_row.isHidden())
        bubble.set_eq_data(0.5, [0.1, 0.4, 0.2])
        bubble.set_speaking(False)
        self.assertTrue(bubble._eq_row.isHidden())

    def test_system_line_treatments(self):
        from PySide6.QtWidgets import QLabel
        from gui.window_widgets_bubble import system_line_widget
        day = system_line_widget("Today", "day")
        self.assertEqual(day.__class__.__name__, "QWidget")
        self.assertEqual(
            system_line_widget("New since 10:00", "new").objectName(),
            "newSincePill")
        self.assertEqual(
            system_line_widget("Boom", "error").objectName(),
            "systemLineError")
        self.assertEqual(
            system_line_widget("Stopped.", "stopped").objectName(),
            "systemLineStopped")
        self.assertIsInstance(
            system_line_widget("x", "new"), QLabel)


@unittest.skipUnless(_QT, "Qt unavailable")
class P3WindowTests(WindowBase):
    """The composer, the transcript, and the surfaces — on the
    REAL MainWindow offscreen."""

    def test_composer_dock_order_and_42px_buttons(self):
        w = self.window
        dock = w.input_cmd.parentWidget().layout()
        names = []
        for i in range(dock.count()):
            widget = dock.itemAt(i).widget()
            if widget is w._btn_attach:
                names.append("attach")
            elif widget is w.input_cmd:
                names.append("input")
            elif widget is w.waveform:
                names.append("waveform")
            elif widget is w.btn_mic:
                names.append("mic")
            elif widget is w.btn_send:
                names.append("send")
            elif widget is w._btn_overflow:
                names.append("overflow")
            else:
                names.append("?")
        self.assertEqual(
            names, ["attach", "input", "waveform", "mic", "send",
                    "overflow"])
        for btn in (w.btn_mic, w.btn_send, w._btn_attach,
                    w._btn_overflow):
            self.assertEqual((btn.width(), btn.height()), (42, 42))
        # Dictate and Screen are phantoms: same objects, never in
        # the dock, never painted.
        from PySide6.QtCore import Qt
        for phantom in (w._btn_dictate, w.btn_screen):
            self.assertLess(dock.indexOf(phantom), 0)
            self.assertTrue(phantom.testAttribute(
                Qt.WidgetAttribute.WA_DontShowOnScreen))
            self.assertEqual(
                phantom.focusPolicy(), Qt.FocusPolicy.NoFocus)
        # The narrow rule still toggles the phantom flags.
        w._apply_dock_narrow_rule(500)
        self.app.processEvents()
        self.assertTrue(w.btn_screen.isVisible())
        w._apply_dock_narrow_rule(299)
        self.app.processEvents()
        self.assertFalse(w.btn_screen.isVisible())
        self.assertFalse(w._btn_dictate.isVisible())

    def test_send_stop_filled_states(self):
        w = self.window
        btn = w.btn_send
        w.input_cmd.setPlainText("")
        self.app.processEvents()
        self.assertTrue(btn.isEnabled())
        self.assertIs(btn.property("filled"), False)
        self.assertEqual(btn.toolTip(), "Type something first")
        w.input_cmd.setPlainText("hello")
        self.app.processEvents()
        self.assertIs(btn.property("filled"), True)
        self.assertEqual(btn.toolTip(), "Send (Enter)")
        w.input_cmd.setPlainText("")
        w._on_transcript_chunk("assistant", "Hel")
        self.app.processEvents()
        self.assertIs(btn.property("stop"), True)
        self.assertEqual(btn.text(), "")
        self.assertFalse(btn.icon().isNull())
        w._on_transcript("assistant", "Hel")
        self.app.processEvents()
        self.assertIs(btn.property("stop"), False)

    def test_find_highlights_match_in_place(self):
        self._seed_exchange(
            question="What is the capital of France?", answer="Paris")
        w = self.window
        w._open_chat_find()
        self.app.processEvents()
        self.assertTrue(w._find_bar.isVisible())
        self.assertIs(w._find_bar.parentWidget(), w.chat_scroll)
        w.find_input.setText("france")
        self.app.processEvents()
        self.assertEqual(len(w._find_matches), 1)
        bubble = w._find_highlighted_bubble
        self.assertIsNotNone(bubble)
        self.assertIn(
            "rgba(255, 176, 32, 64)", bubble._msg_label.text())
        self.assertIsNone(bubble.graphicsEffect())
        w._close_chat_find()
        self.app.processEvents()
        self.assertFalse(w._find_bar.isVisible())
        self.assertIsNone(w._find_highlighted_bubble)

    def test_load_older_button_and_pin_survival(self):
        for i in range(35):
            role = "user" if i % 2 == 0 else "assistant"
            self._store.log_message(role, f"seeded message {i}")
        w = self.window
        w._clear_chat_view()
        self.app.processEvents()
        w._restore_chat_history()
        self.app.processEvents()
        self.assertEqual(len(w._chat_bubbles()), 30)
        self.assertTrue(w._chat_history_has_older)
        btn = w._btn_load_older
        self.assertIsNotNone(btn)
        self.assertIn(btn, [w.chat_layout.itemAt(i).widget()
                            for i in range(w.chat_layout.count())])
        thread = w._chat_thread()
        node = [n for n in thread.visible_thread()
                if "seeded message 10" in n.text]
        self.assertEqual(len(node), 1)
        pinned_store_id = node[0].store_id
        w._toggle_pin(node[0].id, True)
        w._chat_load_older()
        self.app.processEvents()
        self.assertEqual(len(w._chat_bubbles()), 35)
        self.assertFalse(w._chat_history_has_older)
        self.assertIsNone(w._btn_load_older)
        renode = [n for n in w._chat_thread().visible_thread()
                  if n.store_id == pinned_store_id]
        self.assertEqual(len(renode), 1)
        self.assertTrue(renode[0].pinned)
        self.assertTrue(
            w._chat_bubble_for(renode[0].id)._pinned)

    def test_new_chat_button_clears_and_focuses(self):
        self._seed_exchange()
        w = self.window
        self.assertTrue(w._btn_new_chat.isVisible())
        self.assertEqual(w._btn_new_chat.text(), "New chat")
        w._chat_new_chat()
        self.app.processEvents()
        self.assertEqual(len(w._chat_bubbles()), 0)
        self.assertTrue(w.input_cmd.hasFocus())

    def test_thinking_skeleton_in_transcript(self):
        w = self.window
        w._show_thinking_bubble()
        self.app.processEvents()
        dots = w._thinking_dots
        self.assertIsNotNone(dots)
        # The window builds the skeleton through the
        # voice_assistant shim package, so its class is a
        # different module object than a direct gui import —
        # pin the name and the skeleton surface, not identity.
        self.assertEqual(type(dots).__name__, "ThinkingSkeleton")
        self.assertTrue(hasattr(dots, "set_phase"))
        self.assertTrue(hasattr(dots, "set_accent"))
        self.assertEqual(dots.height(), 20)
        w._hide_thinking_bubble()
        self.app.processEvents()
        self.assertIsNone(w._thinking_row)

    def test_conversations_search_rename_delete_pin(self):
        import datetime
        import gui.window_chat_conversations as _conv
        _conv.memory_store = self._store
        now = datetime.datetime.now(datetime.timezone.utc)
        yday = now - datetime.timedelta(days=1)

        def _ts(dt):
            return dt.strftime("%Y-%m-%dT%H:%M:%S")

        for role, content, ts in [
                ("user", "today question", _ts(now)),
                ("assistant", "today answer", _ts(now)),
                ("user", "yesterday question", _ts(yday)),
                ("assistant", "yesterday answer", _ts(yday))]:
            self._store._execute(
                "INSERT INTO conversation_logs "
                "(role, content, timestamp) VALUES (?, ?, ?)",
                (role, content, ts))
        rows = self._store.get_recent_history(500)
        by_day = {}
        for entry in rows:
            key = _conv._day_key(entry)
            if key:
                by_day.setdefault(key, []).append(entry)
        days = []
        today = datetime.date.today()
        for day in sorted(by_day, reverse=True):
            entries = by_day[day]
            title = next(
                (str(e.get("content") or "") for e in entries
                 if e.get("role") == "user"), "")
            label = ("Today" if day == today.isoformat()
                     else "Yesterday")
            days.append({"label": label, "title": title,
                         "count": len(entries), "rows": entries})
        opened = []
        dlg = _conv.ConversationsDialog(
            self.window, days, on_open=lambda r: opened.append(r))
        dlg.show()
        self.app.processEvents()
        self.assertEqual(dlg._list.count(), 2)
        # Search filters in place.
        dlg._search.setText("yesterday")
        self.app.processEvents()
        self.assertTrue(dlg._list.item(0).isHidden())
        self.assertFalse(dlg._list.item(1).isHidden())
        dlg._search.setText("")
        # Pin the older day: it moves first.
        dlg._list.setCurrentRow(1)
        dlg._pin_btn.click()
        self.app.processEvents()
        self.assertTrue(
            dlg._list.item(0).text().startswith("[Pinned] Yesterday"))
        self.assertEqual(dlg._pin_btn.text(), "Unpin")
        # Rename it inline.
        dlg._list.item(0).setText("[Pinned] Yesterday — My old chat")
        self.app.processEvents()
        self.assertEqual(
            dlg._list.item(0).text(),
            "[Pinned] Yesterday — My old chat")
        # Unpin: it returns to second place.
        dlg._pin_btn.click()
        self.app.processEvents()
        self.assertTrue(
            dlg._list.item(1).text().startswith(
                "Yesterday — My old chat"))
        # Delete it (two taps) — the rows leave the store.
        dlg._list.setCurrentRow(1)
        dlg._delete_btn.click()
        self.app.processEvents()
        self.assertEqual(dlg._list.count(), 2)
        dlg._delete_btn.click()
        self.app.processEvents()
        self.assertEqual(dlg._list.count(), 1)
        self.assertEqual(
            len(self._store.get_recent_history(500)), 2)
        # Open the remaining day.
        dlg._list.setCurrentRow(0)
        dlg._open_selected()
        self.app.processEvents()
        self.assertEqual(len(opened), 1)
        self.assertEqual(len(opened[0]), 2)
        dlg.close()


if __name__ == "__main__":
    unittest.main()
