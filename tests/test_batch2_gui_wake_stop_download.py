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
            _thinking_row=SimpleNamespace(itemAt=lambda i: None),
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
class SpeakingStopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_alias()
        cls.app = _QA.instance() or _QA([])

    def _stub(self):
        import gui.window_chat_stream as wcs

        self._wcs = wcs
        fake = _FakeSession("local")
        orig_session = wcs.live_session
        wcs.live_session = fake
        self.addCleanup(setattr, wcs, "live_session", orig_session)
        cuts = []
        orig_audio = wcs.audio_manager
        wcs.audio_manager = SimpleNamespace(
            interrupt_playback=lambda: cuts.append("cut"))
        self.addCleanup(setattr, wcs, "audio_manager", orig_audio)
        stub = SimpleNamespace(
            _live_reply=None,
            _typed_send_future=None,
            _thinking_row=None,
            _dictation_mode=False,
            _voice_state_lbl=None,
        )
        stub._sync_send_button = lambda: None
        from gui.window_chat_stream import ChatStreamMixin

        stub._stop_active_session_turn = (
            lambda s=stub: ChatStreamMixin
            ._stop_active_session_turn(s))
        return stub, fake, cuts

    def test_speaking_keeps_stop_after_text_lands(self):
        from gui.window_chat_stream import ChatStreamMixin

        stub, _fake, _cuts = self._stub()
        ChatStreamMixin._chat_voice_state_update(stub, "SPEAKING")
        self.assertEqual(
            ChatStreamMixin._chat_send_mode(stub), "stop")
        ChatStreamMixin._chat_voice_state_update(stub, "LISTENING")
        self.assertEqual(
            ChatStreamMixin._chat_send_mode(stub), "send")

    def test_stop_click_cuts_speaking_block_reply(self):
        from gui.window_chat_stream import ChatStreamMixin

        stub, fake, cuts = self._stub()
        ChatStreamMixin._chat_voice_state_update(stub, "SPEAKING")
        self.assertTrue(ChatStreamMixin._stop_live_reply(stub))
        self.assertEqual(cuts, ["cut"])
        self.assertEqual(
            fake.calls, ["stop_reply", "interrupt_in_flight"])
        self.assertEqual(
            ChatStreamMixin._chat_send_mode(stub), "send")


@unittest.skipUnless(_QT, "Qt unavailable")
class DisconnectEndsBrowserGoalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_alias()
        cls.app = _QA.instance() or _QA([])

    def _stub(self, connected):
        import gui.window_session_connection as wsc
        import voice_assistant.core.browser.extension_route as route

        self._wsc = wsc
        ended = []
        orig_end = route.end_browser_goal
        route.end_browser_goal = lambda: ended.append(True)
        self.addCleanup(setattr, route, "end_browser_goal", orig_end)
        orig_session = wsc.live_session
        wsc.live_session = SimpleNamespace(is_connected=connected)
        self.addCleanup(setattr, wsc, "live_session", orig_session)
        stub = SimpleNamespace(
            worker=SimpleNamespace(
                is_alive=lambda: True, stop=lambda: None),
            _connected=connected,
            _intentional_disconnect=False,
        )
        stub._cancel_reconnect = lambda: None
        stub._on_status = lambda status: None
        from gui.window_session_connection import (
            SessionConnectionMixin)

        stub._mark_session_provenance = (
            SessionConnectionMixin._mark_session_provenance)
        stub._end_browser_goal = (
            SessionConnectionMixin._end_browser_goal)
        stub._connection_in_flight = (
            lambda s=stub: SessionConnectionMixin
            ._connection_in_flight(s))
        return stub, ended

    def test_disconnect_ends_browser_goal(self):
        from gui.window_session_connection import (
            SessionConnectionMixin)

        stub, ended = self._stub(connected=True)
        SessionConnectionMixin._toggle_connection(stub)
        self.assertEqual(ended, [True])

    def test_cancelled_start_ends_browser_goal(self):
        from gui.window_session_connection import (
            SessionConnectionMixin)

        stub, ended = self._stub(connected=False)
        SessionConnectionMixin._toggle_connection(stub)
        self.assertEqual(ended, [True])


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


class LiteDownloadGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_alias()

    def _session(self, wanted, metered=False, paused=False):
        import voice_assistant.core.config_spec as config_spec
        import voice_assistant.core.power_policy as power_policy
        import voice_assistant.core.voice.lite_client_session as lcs

        self._lcs = lcs
        started = []
        orig_assets = lcs.local_assets
        lcs.local_assets = SimpleNamespace(
            brain_ready=lambda: False,
            whisper_ready=lambda: False,
            voice_ready=lambda: False,
            downloads=SimpleNamespace(
                is_running=lambda: False,
                start=lambda cb: started.append(cb)),
            pack_progress=lambda: {
                "state": "paused" if paused else "idle"},
            auto_start_allowed=lambda: True,
        )
        self.addCleanup(setattr, lcs, "local_assets", orig_assets)
        store = {"setup/local_pack_wanted": wanted, "onboarded": True}
        orig_contains = config_spec.qsettings_contains
        orig_get = config_spec.qsettings_get
        config_spec.qsettings_contains = (
            lambda key, settings=None: key in store)
        config_spec.qsettings_get = (
            lambda key, settings=None: store.get(key, False))
        self.addCleanup(
            setattr, config_spec, "qsettings_contains", orig_contains)
        self.addCleanup(setattr, config_spec, "qsettings_get", orig_get)
        orig_metered = power_policy.detect_metered
        power_policy.detect_metered = lambda reader=None: metered
        self.addCleanup(
            setattr, power_policy, "detect_metered", orig_metered)
        return lcs.LiteLiveSession(), started

    def test_deferred_pack_is_not_downloaded_by_lite(self):
        session, started = self._session(wanted=False)
        session._kick_downloads()
        self.assertEqual(started, [])

    def test_metered_connection_holds_lite_download(self):
        session, started = self._session(wanted=True, metered=True)
        session._kick_downloads()
        self.assertEqual(started, [])

    def test_paused_download_is_not_resumed_by_lite(self):
        session, started = self._session(wanted=True, paused=True)
        session._kick_downloads()
        self.assertEqual(started, [])

    def test_wanted_pack_still_downloads_via_lite(self):
        session, started = self._session(wanted=True)
        session._kick_downloads()
        self.assertEqual(len(started), 1)


@unittest.skipUnless(_QT, "Qt unavailable")
class MeteredDeferralPersistTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_alias()
        cls.app = _QA.instance() or _QA([])

    def test_metered_deferral_persists_pack_not_wanted(self):
        from gui.onboarding import OnboardingDialog
        import gui.onboarding_flow as flow

        dlg = OnboardingDialog()
        self.addCleanup(dlg.deleteLater)
        dlg.brain_choice = "both"
        dlg._download_deferred = False
        dlg._download_metered_deferred = True
        written = {}
        orig = flow.qsettings_set_noted
        flow.qsettings_set_noted = (
            lambda key, value, settings=None: written.__setitem__(
                key, value))
        self.addCleanup(setattr, flow, "qsettings_set_noted", orig)
        dlg._persist_brain_choice()
        self.assertIs(written.get("setup/local_pack_wanted"), False)


if __name__ == "__main__":
    unittest.main()
