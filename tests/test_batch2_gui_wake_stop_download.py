from __future__ import annotations

import os
import sys
import types as _types_mod
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    from PySide6.QtWidgets import QApplication as _QA
    from PySide6.QtWidgets import QLabel as _QLabel
    _QT = True
except Exception:
    _QA = None
    _QLabel = None
    _QT = False

try:
    import sounddevice
except Exception:
    _fake_sd = _types_mod.ModuleType("sounddevice")
    _fake_sd.InputStream = object
    _fake_sd.OutputStream = object
    _fake_sd.query_devices = lambda kind=None: []
    _fake_sd.default = SimpleNamespace(device=(0, 0))
    sys.modules["sounddevice"] = _fake_sd

def _ensure_alias():
    if _QT and "voice_assistant" not in sys.modules:
        _pkg = _types_mod.ModuleType("voice_assistant")
        _pkg.__path__ = [ROOT]
        _core = _types_mod.ModuleType("voice_assistant.core")
        _core.__path__ = [os.path.join(ROOT, "core")]
        sys.modules["voice_assistant"] = _pkg
        sys.modules["voice_assistant.core"] = _core


_ensure_alias()


class _FakeBtn:
    def __init__(self, checked=False):
        self._checked = checked
        self.props = []

    def isChecked(self):
        return self._checked

    def isDown(self):
        return False

    def setProperty(self, name, value):
        self.props.append((name, value))

    def setStyle(self, style):
        pass

    def style(self):
        return None


@unittest.skipUnless(_QT, "Qt unavailable")
class WakeConnectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_alias()
        cls.app = _QA.instance() or _QA([])

    def _stub(self, worker_alive, connect_result=True):
        import gui.window_session_suggestions as wss

        self._wss = wss
        self._orig_audio = wss.audio_manager
        self.audio = SimpleNamespace(is_muted=True)
        wss.audio_manager = self.audio
        self.addCleanup(setattr, wss, "audio_manager", self._orig_audio)
        calls = {"connect": 0, "arm": 0, "lines": [], "states": []}
        stub = SimpleNamespace(
            settings=None,
            worker=SimpleNamespace(is_alive=lambda: worker_alive),
            btn_mute=_FakeBtn(checked=False),
            btn_mic=_FakeBtn(),
            earcons=SimpleNamespace(wake=lambda: None),
            visualizer=SimpleNamespace(
                set_state=lambda state: calls["states"].append(state)),
        )
        stub._add_system = lambda text: calls["lines"].append(text)
        stub._arm_wake_timeout = lambda: calls.__setitem__(
            "arm", calls["arm"] + 1)

        def _connect():
            calls["connect"] += 1
            return connect_result

        stub._start_connection = _connect
        return stub, calls

    def test_wake_with_no_live_session_triggers_connect(self):
        from gui.window_session_suggestions import SessionSuggestionsMixin

        stub, calls = self._stub(worker_alive=False)
        SessionSuggestionsMixin._on_wake_word_activated(stub)
        self.assertEqual(calls["connect"], 1)
        self.assertFalse(self.audio.is_muted)
        self.assertEqual(calls["arm"], 1)
        self.assertTrue(any("connecting" in line for line in calls["lines"]))

    def test_wake_connect_failure_says_so_plainly(self):
        from gui.window_session_suggestions import SessionSuggestionsMixin

        stub, calls = self._stub(worker_alive=False, connect_result=False)
        SessionSuggestionsMixin._on_wake_word_activated(stub)
        self.assertEqual(calls["connect"], 1)
        self.assertTrue(self.audio.is_muted)
        self.assertEqual(calls["arm"], 0)
        self.assertTrue(
            any("could not start a connection" in line
                for line in calls["lines"]))

    def test_wake_while_connected_only_unmutes(self):
        from gui.window_session_suggestions import SessionSuggestionsMixin

        stub, calls = self._stub(worker_alive=True)
        SessionSuggestionsMixin._on_wake_word_activated(stub)
        self.assertEqual(calls["connect"], 0)
        self.assertFalse(self.audio.is_muted)
        self.assertEqual(calls["arm"], 1)
        self.assertEqual(calls["lines"], [])


class _FakeSession:
    def __init__(self, kind):
        self.kind = kind
        self.calls = []

    def stop_reply(self):
        self.calls.append("stop_reply")
        return True

    def interrupt_in_flight(self):
        self.calls.append("interrupt_in_flight")


@unittest.skipUnless(_QT, "Qt unavailable")
class StopReachTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_alias()
        cls.app = _QA.instance() or _QA([])

    def _stub(self, kind):
        import gui.window_chat_stream as wcs

        fake = _FakeSession(kind)
        orig = wcs.live_session
        wcs.live_session = fake
        self.addCleanup(setattr, wcs, "live_session", orig)
        lines = []
        stub = SimpleNamespace(
            _live_reply=None,
            _typed_send_future=None,
            _thinking_row=object(),
            _chat_send_generation=3,
            _chat_send_text="hello",
        )
        stub._hide_thinking_bubble = lambda: setattr(
            stub, "_thinking_row", None)
        stub._add_system = lambda text: lines.append(text)
        stub._sync_send_button = lambda: None
        return stub, fake, lines

    def test_stop_reaches_active_inner_for_each_brain_kind(self):
        from gui.window_chat_stream import ChatStreamMixin

        for kind in ("live", "local", "cloud", "lite"):
            with self.subTest(kind=kind):
                stub, fake, lines = self._stub(kind)
                stub._stop_active_session_turn = (
                    lambda s=stub: ChatStreamMixin
                    ._stop_active_session_turn(s))
                self.assertTrue(ChatStreamMixin._stop_live_reply(stub))
                self.assertEqual(
                    fake.calls, ["stop_reply", "interrupt_in_flight"])
                self.assertEqual(lines, ["Stopped."])
                self.assertIsNone(stub._thinking_row)


@unittest.skipUnless(_QT, "Qt unavailable")
class FirstRunDownloadConsentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_alias()
        cls.app = _QA.instance() or _QA([])

    def _dialog(self):
        from gui.onboarding import OnboardingDialog

        dlg = OnboardingDialog()
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_pack_size_text_comes_from_tier_data(self):
        from gui.onboarding import OnboardingDialog
        from voice_assistant.core.gui_facade import local_assets

        eff = local_assets.effective_model()
        tier = local_assets.MODEL_TIERS.get(eff.get("tier") or "")
        text = OnboardingDialog._pack_size_text()
        if tier:
            self.assertIn("%g GB" % float(tier["gb"]), text)
        self.assertIn("ears and voice", text)

    def test_first_run_surface_shows_size_and_defer_path(self):
        dlg = self._dialog()
        if dlg._setup_page is None:
            self.skipTest("pack already complete on this machine")
        self.assertIn("GB", dlg._step_time.text())
        self.assertIn("download", dlg._step_time.text().lower())
        hello_text = " ".join(
            w.text() for w in dlg._hello_page.findChildren(_QLabel))
        self.assertIn("GB", hello_text)
        self.assertIn("metered", hello_text)
        checkbox = dlg._download_later_checkbox
        self.assertFalse(dlg._download_deferred)
        checkbox.setChecked(True)
        self.assertTrue(dlg._download_deferred)
        dlg._maybe_start_downloads()
        self.assertFalse(dlg._downloads_kicked)

    def test_metered_connection_defers_download_with_note(self):
        dlg = self._dialog()
        if dlg._setup_page is None:
            self.skipTest("pack already complete on this machine")
        from voice_assistant.core.gui_facade import power_policy

        orig = power_policy.detect_metered
        power_policy.detect_metered = lambda reader=None: True
        self.addCleanup(setattr, power_policy, "detect_metered", orig)
        dlg._maybe_start_downloads()
        self.assertFalse(dlg._downloads_kicked)
        self.assertTrue(dlg._download_metered_deferred)
        self.assertIn("metered", dlg._step_time.text())
        self.assertIn("GB", dlg._step_time.text())


if __name__ == "__main__":
    unittest.main()
