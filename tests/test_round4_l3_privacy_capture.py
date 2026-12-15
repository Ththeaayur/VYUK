import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import record_family as rf


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        rf.configure(data_dir=self._tmp.name)
        rf._private_line_written = False
        rf._egress_dedupe_last.clear()
        from core import config as _cfg

        self._cfg = _cfg
        self._old_private = getattr(_cfg.config, "private_mode", False)
        _cfg.config.private_mode = False

    def tearDown(self):
        self._cfg.config.private_mode = self._old_private
        rf.reset_configuration()
        self._tmp.cleanup()

    def entries(self):
        return [e["data"] for e in rf.read_ledger(limit=50)]


class DirectGoogleReadLedgerTests(LedgerCase):
    def test_next_events_records_deduped_calendar_request(self):
        import core.google_services_calendar as cal

        with mock.patch.object(
                cal, "_calendar_service_or_none", return_value=object()), \
                mock.patch.object(
                    cal, "_fetch_events_paged", return_value=([], {})):
            self.assertEqual(cal.next_events(), [])
            self.assertEqual(cal.next_events(), [])
        rows = self.entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["destination"], "google-calendar")
        self.assertEqual(rows[0]["what"], "calendar-request")

    def test_unread_count_records_deduped_mail_request(self):
        import core.google_services_gmail as gmail

        svc = mock.MagicMock()
        svc.users.return_value.messages.return_value.list \
            .return_value.execute.return_value = {
                "messages": [{"id": "m1"}], "resultSizeEstimate": 1}
        with mock.patch.object(
                gmail, "_mail_read_service_or_failure",
                return_value=(svc, None)), \
                mock.patch.object(
                    gmail, "_read_scope_failure", return_value=None), \
                mock.patch.object(
                    gmail, "_active_snooze_ids", return_value=set()):
            self.assertEqual(gmail.unread_count(), 1)
            self.assertEqual(gmail.unread_count(), 1)
        rows = self.entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["destination"], "google-gmail")
        self.assertEqual(rows[0]["what"], "mail-request")

    def test_ytdlp_extract_records_search_query(self):
        from core import music_player_rungs as rungs

        fake = types.ModuleType("yt_dlp")
        fake.__version__ = rungs._YTDLP_PINNED

        class FakeDL:
            def __init__(self, options):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, query, download=False):
                return {"url": "https://example.invalid/s",
                        "title": "Song"}

        fake.YoutubeDL = FakeDL
        with mock.patch.dict(sys.modules, {"yt_dlp": fake}):
            found = rungs._ytdlp_extract("secret song query")
        self.assertIsNotNone(found)
        rows = self.entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["destination"], "youtube")
        self.assertEqual(rows[0]["what"], "search-query")
        self.assertNotIn("secret song query", repr(rows))


class CaptureLoopDenylistTests(unittest.TestCase):
    def test_latest_frame_refuses_and_stops_when_denylisted(self):
        import numpy as np

        from core import capture_guard
        from core.desktop import screen_capture as sc

        class Backend:
            backend_name = "injected"

            def __init__(self):
                self.stopped = False

            def outputs(self):
                return [{"index": 1, "x": 0, "y": 0, "width": 10,
                         "height": 10, "primary": True}]

            def start_loop(self, monitor, region, fps):
                pass

            def latest_loop_frame(self):
                return np.zeros((10, 10, 3), dtype=np.uint8), 1.0

            def stop_loop(self):
                self.stopped = True

        backend = Backend()
        capture_guard.set_probe(lambda: ("notepad", "Notes"))
        capture_guard.set_windows_probe(lambda: [("notepad", "Notes")])
        try:
            started = sc.start_capture(backend=backend)
            self.assertTrue(started["ok"], started)
            capture_guard.set_probe(lambda: ("keepassxc", "Vault"))
            frame = sc.latest_frame()
        finally:
            sc.stop_capture()
            capture_guard.clear_probe()
            capture_guard.clear_windows_probe()
        self.assertFalse(frame["ok"])
        self.assertIn("denylist", frame["reason"])
        self.assertTrue(backend.stopped)


class AnticipationDenylistTests(unittest.TestCase):
    def test_empty_caller_lists_cannot_disable_denylist(self):
        from core.anticipation_capture import ActivityCaptureSession

        session = ActivityCaptureSession(processes=[], title_keywords=[])
        session.grant_opt_in()
        session.set_indicator("activity_stream")
        event, reason = session.emit("keepassxc", "Vault", 1.0)
        self.assertIsNone(event)
        self.assertIn("suppressed", reason)
        event, reason = session.emit("chrome", "Online Banking", 2.0)
        self.assertIsNone(event)
        self.assertIn("suppressed", reason)


class MicHandlerConsentTests(unittest.TestCase):
    def test_mic_handlers_refuse_before_recording_when_guard_denies(self):
        from core import skills_senses_checks as senses

        with mock.patch(
                "core.capture_guard.ensure_capture_allowed",
                return_value=(False, "Microphone is switched off")), \
                mock.patch.object(senses, "_record_seconds") as record:
            for call in (senses.mic_check, senses.room_noise_level,
                         lambda: senses.voice_note(1),
                         lambda: senses.listen_for_sound("start")):
                out = call()
                self.assertIn("switched off", out)
            record.assert_not_called()


class BrowserScreenshotDenylistTests(unittest.TestCase):
    def test_screenshot_refuses_denylisted_page_title(self):
        from core import capture_guard
        from core.desktop import browser_nav

        class Page:
            def title(self):
                return "Online Banking - Sign in"

            def screenshot(self, path=None):
                raise AssertionError("screenshot must not run")

        capture_guard.set_probe(lambda: ("chrome", "Online Banking"))
        capture_guard.set_windows_probe(
            lambda: [("chrome", "Online Banking")])
        try:
            with mock.patch.object(
                    browser_nav, "_need_connection", return_value=None), \
                    mock.patch.object(
                        browser_nav, "_active_page", return_value=Page()):
                out = browser_nav._impl_screenshot("")
        finally:
            capture_guard.clear_probe()
            capture_guard.clear_windows_probe()
        self.assertIn("denylist", out)


class CallMicConsentTests(unittest.TestCase):
    def test_start_mic_refuses_when_guard_denies(self):
        from core.desktop.call_control import _AiortcBackend

        backend = _AiortcBackend.__new__(_AiortcBackend)
        backend._mic_on = False
        backend._mic = None
        with mock.patch(
                "core.capture_guard.ensure_capture_allowed",
                return_value=(False, "Microphone is switched off")):
            backend._start_mic()
        self.assertFalse(backend._mic_on)
        self.assertIsNone(backend._mic)


if __name__ == "__main__":
    unittest.main()
