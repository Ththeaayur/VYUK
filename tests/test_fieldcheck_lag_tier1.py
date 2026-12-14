import importlib
import os
import pathlib
import sys
import time
import unittest

try:
    from PySide6.QtWidgets import QApplication as _QApp
    _QT_AVAILABLE = True
except Exception:
    _QT_AVAILABLE = False

import tests.test_journey_gui_path as _journey_mod

_TREE = pathlib.Path(__file__).resolve().parent.parent

_WORDS = ("lorem ipsum dolor sit amet consectetur adipiscing elit sed do "
          "eiusmod tempor incididunt ut labore et dolore magna aliqua "
          "enim ad minim veniam quis nostrud exercitation ullamco "
          "laboris nisi aliquip ex ea commodo consequat duis aute "
          "irure in reprehenderit voluptate velit esse cillum fugiat "
          "nulla pariatur excepteur sint occaecat cupidatat non "
          "proident sunt culpa qui officia deserunt mollit anim id "
          "est laborum ").split()


class _StreamHost:
    def __init__(self, bubble):
        self._live_reply = None
        self._bubble = bubble
        self.pushes = 0
        self._orig_update = bubble.update_stream
        bubble.update_stream = self._counting_update

    def _counting_update(self, html, plain):
        self.pushes += 1
        return self._orig_update(html, plain)

    def _chat_drop_stopped_arrival(self):
        return False

    def _flush_live_reveal(self, live):
        from voice_assistant.gui import window_chat_stream as stream_mod
        return stream_mod.ChatStreamMixin._flush_live_reveal(self, live)

    def _push_live_reveal(self, live):
        from voice_assistant.gui import window_chat_stream as stream_mod
        return stream_mod.ChatStreamMixin._push_live_reveal(self, live)

    def _chat_set_streaming(self, on):
        pass

    def _hide_thinking_bubble(self):
        pass

    def _start_live_bubble(self):
        return self._bubble, 1

    def _sync_send_button(self):
        pass

    def _fit_chat_item(self, widget):
        pass

    def _scroll_chat_to_bottom(self):
        pass


def _install_memory_stub():
    mem_mod = sys.modules.get("voice_assistant.core.memory.memory")
    if mem_mod is None:
        return

    class _MemStub:
        def get_recent_history(self, *a, **k):
            return []

        def __getattr__(self, _name):
            return lambda *a, **k: []

    mem_mod.memory_store = _MemStub()
    try:
        import voice_assistant.core.gui_facade as _facade
        _facade.memory_store = mem_mod.memory_store
    except Exception:
        pass


def _build_window(case):
    from PySide6.QtCore import QSettings as _QSettings
    _QSettings("NovaAI", "Nova").setValue("onboarded", True)
    mw = importlib.import_module("voice_assistant.gui.main_window")
    window = mw.MainWindow()
    case._window = window
    return window


class _LagHarness(unittest.TestCase):
    def setUp(self):
        if not _QT_AVAILABLE:
            raise unittest.SkipTest("PySide6 unavailable")
        self._journey = _journey_mod.TestGuiJourney(
            "test_open_home_palette_action_ledger")
        self._journey.setUp()
        try:
            self.app = _QApp.instance() or _QApp([])
        except Exception as exc:
            raise unittest.SkipTest(
                "QApplication unavailable: %s" % (exc,))
        _install_memory_stub()

    def tearDown(self):
        self._journey.tearDown()

    def _pump(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.002)


class StreamThrottleTests(_LagHarness):
    def _host_with_bubble(self):
        bub_mod = importlib.import_module(
            "voice_assistant.gui.window_widgets_bubble")
        bubble = bub_mod.ChatBubble("VYUK", "", False)
        bubble.resize(640, 200)
        bubble.show()
        self.app.processEvents()
        return _StreamHost(bubble), bubble

    def test_burst_of_chunks_pushes_at_most_twice(self):
        from voice_assistant.gui import window_chat_stream as stream_mod
        host, _bubble = self._host_with_bubble()
        for i in range(50):
            stream_mod.ChatStreamMixin._on_transcript_chunk(
                host, "assistant", _WORDS[i % len(_WORDS)] + " ")
        self.assertLessEqual(host.pushes, 2)

    def test_throttled_stream_still_catches_up_to_full_text(self):
        from voice_assistant.gui import window_chat_stream as stream_mod
        host, bubble = self._host_with_bubble()
        for i in range(50):
            stream_mod.ChatStreamMixin._on_transcript_chunk(
                host, "assistant", _WORDS[i % len(_WORDS)] + " ")
        time.sleep(0.15)
        stream_mod.ChatStreamMixin._on_transcript_chunk(
            host, "assistant", "final ")
        self.app.processEvents()
        full = " ".join(_WORDS[i % len(_WORDS)] for i in range(50))
        full += " final"
        self.assertEqual(bubble._plain_text, full)

    def test_steady_chunks_push_at_most_fifteen_in_one_second(self):
        from voice_assistant.gui import window_chat_stream as stream_mod
        host, bubble = self._host_with_bubble()
        start = time.monotonic()
        for i in range(30):
            stream_mod.ChatStreamMixin._on_transcript_chunk(
                host, "assistant", _WORDS[i % len(_WORDS)] + " ")
            self.app.processEvents()
            time.sleep(0.03)
        elapsed = time.monotonic() - start
        self.assertLessEqual(host.pushes, int(elapsed / 0.1) + 2)
        self.assertGreaterEqual(host.pushes, 5)
        self._pump(0.25)
        full = " ".join(_WORDS[i % len(_WORDS)] for i in range(30))
        self.assertEqual(bubble._plain_text, full)


class TelemetryHiddenTests(_LagHarness):
    def _shown_window(self):
        window = _build_window(self._journey)
        window.show()
        self.app.processEvents()
        return window

    def test_hidden_window_and_orb_rearm_telemetry_at_one_second(self):
        window = self._shown_window()
        window.hide()
        mini = getattr(window, "mini_orb", None)
        if mini is not None:
            mini.hide()
        self.app.processEvents()
        window._on_audio_timer()
        self.assertEqual(window.audio_timer.interval(), 1000)

    def test_hidden_window_skips_ribbon_and_arc_pushes(self):
        window = self._shown_window()
        ribbon = getattr(window, "wave_ribbon", None)
        arc = getattr(window, "mic_level_arc", None)
        if arc is None:
            raise unittest.SkipTest("no mic arc on this window")
        pushes = []
        if ribbon is not None:
            orig_push = ribbon.push
            ribbon.push = lambda *a, **k: pushes.append(True)
        arc_calls = []
        orig_level = arc.set_level
        arc.set_level = lambda *a, **k: arc_calls.append(True)
        try:
            window.hide()
            self.app.processEvents()
            window._sync_audio_telemetry()
            window._sync_audio_telemetry()
            self.assertEqual(pushes, [])
            self.assertEqual(arc_calls, [])
            window.show()
            self.app.processEvents()
            window._sync_audio_telemetry()
            self.assertGreaterEqual(len(arc_calls), 1)
        finally:
            if ribbon is not None:
                ribbon.push = orig_push
            arc.set_level = orig_level

    def test_visible_window_rearms_telemetry_at_25ms(self):
        window = self._shown_window()
        window._on_audio_timer()
        self.assertEqual(window.audio_timer.interval(), 25)

    def test_hidden_main_window_with_visible_orb_keeps_25ms(self):
        window = self._shown_window()
        mini = getattr(window, "mini_orb", None)
        if mini is None:
            raise unittest.SkipTest("no mini orb on this window")
        mini.show()
        window.hide()
        self.app.processEvents()
        window._on_audio_timer()
        self.assertEqual(window.audio_timer.interval(), 25)


if __name__ == "__main__":
    unittest.main()
