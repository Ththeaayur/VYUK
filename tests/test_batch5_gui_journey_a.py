import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import sounddevice  # noqa: F401
except Exception:
    sys.modules["sounddevice"] = types.ModuleType("sounddevice")

try:
    from PySide6.QtWidgets import (  # noqa: E402
        QApplication, QLabel, QPushButton)
except Exception as exc:
    raise unittest.SkipTest(f"Qt unavailable: {exc}")

from core import setup_pieces as sp  # noqa: E402
from core.browser import extension_route as route  # noqa: E402
from gui.room_home import update_line_for  # noqa: E402

_APP = QApplication.instance() or QApplication([])
_VA_SNAPSHOT = None


def setUpModule():
    global _VA_SNAPSHOT
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    pkg = types.ModuleType("voice_assistant")
    pkg.__path__ = [str(ROOT)]
    core = types.ModuleType("voice_assistant.core")
    core.__path__ = [str(ROOT / "core")]
    gui = types.ModuleType("voice_assistant.gui")
    gui.__path__ = [str(ROOT / "gui")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    sys.modules["voice_assistant.gui"] = gui


def tearDownModule():
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        del sys.modules[key]
    if _VA_SNAPSHOT:
        sys.modules.update(_VA_SNAPSHOT)


class _Grants:
    def __init__(self, states, session=()):
        self._states = dict(states)
        self._session = set(session)

    def get_state(self, pid):
        return self._states.get(pid, "unknown")

    def get_record(self, pid):
        return {"state": self._states.get(pid, "unknown")}

    def has_session_grant(self, pid):
        return pid in self._session


class SetupSignalTests(unittest.TestCase):
    def test_browser_grant_alone_is_not_done(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        sig = sp.live_signals(
            data_dir=tmp,
            grants=_Grants({"browser": "granted",
                            "microphone": "granted"}),
            browser_probe=lambda: False)
        self.assertFalse(sig["browser"])
        self.assertTrue(sig["mic"])

    def test_browser_connected_is_done(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        sig = sp.live_signals(
            data_dir=tmp, grants=_Grants({}),
            browser_probe=lambda: True)
        self.assertTrue(sig["browser"])

    def test_mic_session_grant_counts_this_session(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        sig = sp.live_signals(
            data_dir=tmp,
            grants=_Grants({}, session={"microphone"}),
            browser_probe=lambda: False)
        self.assertTrue(sig["mic"])

    def test_mic_allow_once_resolves_the_piece(self):
        store = {sp.DECLINED_KEY: ""}
        sp.record_mic_allow_once(
            get_fn=lambda key: store.get(key, ""),
            set_fn=lambda key, value: store.__setitem__(key, value))
        self.assertIn("mic", sp.read_declines(store))
        state = sp.setup_card_state(
            onboarded=True,
            signals={pid: False for pid in sp.SETUP_PIECES},
            declines=sp.read_declines(store),
            snoozed_until=None)
        self.assertNotIn("mic", state["unfinished"])

    def test_no_store_listing_is_ready_today(self):
        self.assertFalse(route.store_listing_ready("chrome"))
        self.assertFalse(route.store_listing_ready("edge"))
        self.assertFalse(route.store_listing_ready("firefox"))
        folder = route.bundled_extension_dir()
        self.assertTrue(folder)
        self.assertTrue(
            (pathlib.Path(folder) / "manifest.json").is_file())


class BrowserConnectTests(unittest.TestCase):
    def setUp(self):
        from voice_assistant.core.gui_facade import (
            permission_grants as pg)

        self._tmp = tempfile.TemporaryDirectory()
        self._pg = pg
        pg.set_path_override(
            pathlib.Path(self._tmp.name) / "grants.json")
        pg.clear_session_grants()

    def tearDown(self):
        self._pg.clear_path_override()
        self._pg.clear_session_grants()
        self._tmp.cleanup()

    def _run_flow(self, ready, browser="chrome"):
        import gui.browser_connect_widget as widget_mod
        from gui.browser_connect_widget import BrowserConnectWidget
        from voice_assistant.core.browser import (
            extension_route as live_route)

        opened = []
        patches = [
            mock.patch.object(
                live_route, "ensure_browser_extension",
                return_value={"channel_started": True,
                              "channel_message": "listening"}),
            mock.patch.object(
                live_route, "extension_probe",
                return_value=(False, "not connected yet")),
            mock.patch.object(
                live_route, "detect_browser",
                return_value=browser),
            mock.patch.object(
                live_route, "store_listing_ready",
                return_value=ready),
            mock.patch.object(
                live_route, "bundled_extension_dir",
                return_value="/tmp/vyuk/browser_extension"),
            mock.patch.object(
                live_route, "bundled_extension_manifest",
                return_value=("/tmp/vyuk/browser_extension/"
                              "manifest.json")),
            mock.patch.object(
                live_route, "store_url",
                return_value="https://example.test/store"),
            mock.patch.object(
                widget_mod.QDesktopServices, "openUrl",
                side_effect=lambda url: opened.append(
                    url.toString())),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        widget = BrowserConnectWidget()
        self.addCleanup(widget.deleteLater)
        return widget.run_connect_extension_for_tests(), opened

    def test_pre_store_path_never_opens_a_store_page(self):
        result, opened = self._run_flow(ready=False)
        self.assertEqual(result["state"], "extension-awaiting")
        self.assertEqual(opened, [])
        self.assertIn("not in a browser store yet",
                      result["message"])
        self.assertIn("Load unpacked", result["message"])
        self.assertIn("/tmp/vyuk/browser_extension",
                      result["message"])
        self.assertIn("Connect Chrome directly instead",
                      result["message"])

    def test_firefox_pre_store_names_the_manifest_file(self):
        result, opened = self._run_flow(ready=False,
                                        browser="firefox")
        self.assertEqual(result["state"], "extension-awaiting")
        self.assertEqual(opened, [])
        self.assertIn("about:debugging", result["message"])
        self.assertIn("Load Temporary Add-on", result["message"])
        self.assertIn("/tmp/vyuk/browser_extension/manifest.json",
                      result["message"])
        self.assertIn("Firefox restart", result["message"])
        self.assertNotIn("Install Add-on From File",
                         result["message"])

    def test_published_listing_opens_the_store_page(self):
        result, opened = self._run_flow(ready=True)
        self.assertEqual(result["state"], "extension-awaiting")
        self.assertEqual(opened, ["https://example.test/store"])
        self.assertIn("add the VYUK add-on", result["message"])


class SetupRoutingTests(unittest.TestCase):
    def _window(self):
        from gui.window_shell_assistant import ShellAssistantMixin

        win = object.__new__(ShellAssistantMixin)
        win.calls = []
        win._open_browser_connect_dialog = lambda: win.calls.append(
            "browser-dialog")
        win.show_settings_card = lambda title: win.calls.append(
            ("settings", title))
        win._run_onboarding = lambda: win.calls.append("wizard")
        return win

    def test_each_piece_routes_to_its_real_surface(self):
        win = self._window()
        for piece in ("google", "gmail", "calendar", "browser",
                      "mic"):
            win._open_setup_piece(piece)
        self.assertEqual(win.calls, [
            ("settings", "Your world"),
            ("settings", "Your world"),
            ("settings", "Your world"),
            "browser-dialog",
            ("settings", "Permissions"),
        ])

    def test_finish_setup_opens_first_open_piece_not_wizard(self):
        win = self._window()
        win._setup_unfinished = ["browser", "mic"]
        win._on_finish_setup_clicked()
        self.assertEqual(win.calls, ["browser-dialog"])

    def test_finish_setup_wizard_only_when_no_piece_open(self):
        win = self._window()
        win._setup_unfinished = []
        win._on_finish_setup_clicked()
        self.assertEqual(win.calls, ["wizard"])


class ChildLinkTests(unittest.TestCase):
    def test_every_hidden_page_is_mouse_reachable(self):
        from gui.window_pages_activity import PagesActivityMixin

        win = object.__new__(PagesActivityMixin)
        shown = []
        win._show_page = lambda index: shown.append(index)
        pairs = (("Calendar", 8), ("Inbox", 9), ("Calls", 11),
                 ("Doctor", 7), ("Pulse", 5), ("Senses", 6),
                 ("Finance", 13), ("Contacts", 10),
                 ("Notes", 12), ("Devices", 14))
        wrap = win._child_page_links(pairs)
        self.addCleanup(wrap.deleteLater)
        for label, _index in pairs:
            wrap._child_link_buttons[label].click()
        self.assertEqual(
            shown, [index for _label, index in pairs])
        self.assertEqual(
            set(shown), {5, 6, 7, 8, 9, 10, 11, 12, 13, 14})

    def test_primary_headers_carry_the_child_links(self):
        activity = (ROOT / "gui" / "window_pages_activity.py") \
            .read_text(encoding="utf-8")
        memory = (ROOT / "gui" / "window_pages_memory.py") \
            .read_text(encoding="utf-8")
        settings = (ROOT / "gui" / "window_settings.py") \
            .read_text(encoding="utf-8")
        for label in ("Calendar", "Inbox", "Calls", "Doctor",
                      "Pulse", "Senses", "Finance"):
            self.assertIn(f'("{label}",', activity)
        for label in ("Contacts", "Notes"):
            self.assertIn(f'("{label}",', memory)
        self.assertIn('("Devices", 14)', settings)


class DeclinedHomeTests(unittest.TestCase):
    def _facade(self):
        import voice_assistant.core.gui_facade as facade

        return facade

    def test_services_and_messages_render_declined_neutral(self):
        from gui.window_home_hud import HomeHudMixin

        win = object.__new__(HomeHudMixin)
        win._home_services_body = QLabel("")
        win._home_comms_body = QLabel("")
        win._declined_setup_pieces = lambda: {
            "browser", "gmail", "calendar", "google"}
        facade = self._facade()
        fake_sp = types.SimpleNamespace(
            browser_connected=lambda: False,
            declined_pieces=lambda: {
                "browser", "gmail", "calendar", "google"})
        fake_gs = types.SimpleNamespace(
            is_connected=lambda: False)
        with mock.patch.object(facade, "setup_pieces", fake_sp,
                               create=True), \
                mock.patch.object(facade, "google_services",
                                  fake_gs, create=True):
            win._refresh_home_services()
            win._refresh_home_comms()
        text = win._home_services_body.text()
        self.assertIn("Browser: off (your choice)", text)
        self.assertIn("Calendar: off (your choice)", text)
        self.assertIn("Gmail: off (your choice)", text)
        self.assertNotIn("not connected", text)
        self.assertEqual(win._home_comms_body.text(),
                         "Mail: off (your choice).")

    def test_services_browser_agrees_with_setup_signal(self):
        from gui.window_home_hud import HomeHudMixin

        win = object.__new__(HomeHudMixin)
        win._home_services_body = QLabel("")
        win._declined_setup_pieces = lambda: set()
        facade = self._facade()
        fake_sp = types.SimpleNamespace(
            browser_connected=lambda: True)
        fake_gs = types.SimpleNamespace(
            is_connected=lambda: True)
        with mock.patch.object(facade, "setup_pieces", fake_sp,
                               create=True), \
                mock.patch.object(facade, "google_services",
                                  fake_gs, create=True):
            win._refresh_home_services()
        self.assertIn("Browser: connected",
                      win._home_services_body.text())

    def test_briefing_declined_hides_connect_prompt(self):
        import gui.window_shell_briefing as briefing_mod
        from gui.window_shell_briefing import ShellBriefingMixin

        win = object.__new__(ShellBriefingMixin)
        win.briefing_schedule = QLabel("")
        win.briefing_summary = None
        win.btn_connect_calendar = QPushButton("Connect")
        win.btn_connect_calendar.setVisible(True)
        facade = self._facade()
        fake_sp = types.SimpleNamespace(
            declined_pieces=lambda: {"calendar", "google"})
        fake_scheduler = types.SimpleNamespace(
            get_all_reminders=lambda: [])
        with mock.patch.object(facade, "setup_pieces", fake_sp,
                               create=True), \
                mock.patch.object(briefing_mod, "scheduler",
                                  fake_scheduler):
            win._render_briefing_schedule(
                None, ok=True, connected=False)
        self.assertEqual(win.briefing_schedule.text(),
                         "Calendar: off (your choice)")
        self.assertTrue(win.btn_connect_calendar.isHidden())


class ManualUpdateTests(unittest.TestCase):
    def _window(self):
        from gui.window_brain_services import BrainServicesMixin

        win = object.__new__(BrainServicesMixin)
        win.update_label = QLabel("")
        win.btn_updates = QPushButton("Check for updates")
        win._update_info = None
        win._update_busy = False
        win._refresh_early_updates_checkbox = lambda: None
        win._refresh_update_buttons = lambda: None
        win._refresh_home_update_line_safe = lambda: None
        win._stop_update_progress_timer = lambda: None
        win._set_update_progress_visible = lambda visible: None
        win._set_metered_buttons_visible = lambda visible: None
        return win

    def test_check_available_offers_download_page(self):
        win = self._window()
        message = (
            "This installed copy cannot update itself in place. "
            "Download the new installer for VYUK 9.9.9 from "
            "https://example.test/download and run it to update. "
            "Nothing was downloaded or changed.")
        payload = json.dumps({
            "state": "available", "version": "9.9.9",
            "current_version": "1.0.0", "applies": True,
            "manual_install": True,
            "download_url": "https://example.test/download",
            "message": message, "notes": ""})
        win._on_update_check_completed("available", payload)
        self.assertEqual(win.btn_updates.text(),
                         "Open download page")
        self.assertIn(message, win.update_label.text())
        self.assertTrue(win._update_info["manual_install"])

    def test_manual_click_opens_page_without_staging(self):
        win = self._window()
        win._update_info = {
            "version": "9.9.9", "manual_install": True,
            "download_url": "https://example.test/download",
            "message": "manual"}
        opened = []
        from PySide6.QtGui import QDesktopServices

        with mock.patch.object(
                QDesktopServices, "openUrl",
                side_effect=lambda url: opened.append(
                    url.toString()) or True):
            win._on_updates_clicked()
        self.assertEqual(opened, ["https://example.test/download"])
        self.assertFalse(win._update_busy)

    def test_stage_completed_shows_message_as_is(self):
        win = self._window()
        win._update_info = {
            "version": "9.9.9", "manual_install": True,
            "download_url": "https://example.test/download"}
        message = (
            "This installed copy cannot update itself in place. "
            "Nothing was downloaded or changed.")
        win._on_update_stage_completed("needs_manual", message)
        self.assertEqual(win.update_label.text(), message)
        self.assertNotIn("didn't finish", win.update_label.text())
        self.assertEqual(win.btn_updates.text(),
                         "Open download page")

    def test_home_offer_line_matches_voice_wording(self):
        message = (
            "This installed copy cannot update itself in place. "
            "Download the new installer for VYUK 9.9.9 from "
            "https://example.test/download and run it to update. "
            "Nothing was downloaded or changed.")
        shown = update_line_for(
            {"version": "9.9.9", "applies": True,
             "manual_install": True,
             "download_url": "https://example.test/download",
             "message": message}, None)
        self.assertTrue(shown["visible"])
        self.assertEqual(shown["action"], "download_page")
        self.assertEqual(
            shown["text"],
            f"VYUK 9.9.9 is available. {message}")


if __name__ == "__main__":
    unittest.main()
