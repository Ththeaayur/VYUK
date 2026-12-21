import unittest
from unittest import mock

from core import app_settings as aps
from core import permission_grants as pg
from core import settings_voice as sv
from core.config import config


class _Store:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def value(self, key, default=None):
        return self.data.get(key, default)

    def setValue(self, key, value):
        self.data[key] = value

    def remove(self, key):
        self.data.pop(key, None)

    def contains(self, key):
        return key in self.data

    def sync(self):
        pass


class RouteHonestyTests(unittest.TestCase):
    def setUp(self):
        sv.reset_for_tests()
        self.addCleanup(sv.reset_for_tests)
        patcher = mock.patch.object(
            pg, "revoke_session_grant")
        self.revoke = patcher.start()
        self.addCleanup(patcher.stop)
        for name, value in (("get_state", "denied"),
                            ("has_session_grant", False)):
            patcher = mock.patch.object(
                pg, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_value_field_cannot_hijack_route(self):
        for setting, value in (("banana", "everything off"),
                               ("banana", "camera off"),
                               ("thing", "mic off")):
            routed = sv.route_voice_settings_request(
                setting, value)
            self.assertEqual(routed["kind"], "class_b")
            self.assertIsNone(sv.pending_gui_action())
        self.revoke.assert_not_called()

    def test_negated_requests_left_as_is(self):
        for setting, value in (
                ("don't wipe", ""), ("never delete everything", ""),
                ("don't connect", ""), ("no api key", ""),
                ("everything", "don't turn off"),
                ("don't always allow camera", "")):
            routed = sv.route_voice_settings_request(
                setting, value)
            self.assertEqual(routed["kind"], "unknown", setting)
            self.assertIn("nothing was changed",
                          routed["message"])
            self.assertIsNone(sv.pending_gui_action())
        self.revoke.assert_not_called()
        routed = sv.route_voice_settings_request(
            "don't connect, add a key", "")
        self.assertEqual(routed["kind"], "class_c")

    def test_permission_compounds_and_always_precedence(self):
        for setting in ("camera roll", "screen time",
                        "files app", "chrome tab"):
            routed = sv.route_voice_settings_request(
                setting, "off")
            self.assertEqual(routed["kind"], "class_b", setting)
        self.revoke.assert_not_called()
        for setting in ("always allow api key",
                        "always allow everything"):
            routed = sv.route_voice_settings_request(setting, "")
            self.assertEqual(routed["kind"], "always_allow")
            self.assertIsNone(sv.pending_gui_action())
        routed = sv.route_voice_settings_request(
            "allow", "the camera")
        self.assertEqual(routed["kind"], "class_a")
        routed = sv.route_voice_settings_request("camera", "off")
        self.assertEqual(routed["kind"], "class_a")
        self.revoke.assert_called_once_with("camera")

    def test_blanket_forms_and_no_direction(self):
        routed = sv.route_voice_settings_request("all", "off")
        self.assertEqual(routed["kind"], "deny_all")
        routed = sv.route_voice_settings_request(
            "all settings", "on")
        self.assertEqual(routed["kind"], "blanket")
        routed = sv.route_voice_settings_request("everything", "")
        self.assertEqual(routed["kind"], "blanket")
        self.assertNotIn("turn everything on",
                         routed["message"])
        self.assertIn("nothing was changed", routed["message"])

    def test_echo_forgery_cleaned(self):
        text = sv.grant_session_by_voice("evil\u202e\nname")
        self.assertNotIn("\u202e", text)
        self.assertNotIn("\n", text)
        sv.request_gui_action(
            "open_settings", card="Perm\u202eissions\nx",
            permission="cam\u202eera")
        action = sv.pending_gui_action()
        self.assertNotIn("\u202e", action["card"])
        self.assertNotIn("\u202e", action["permission"])


class PersistenceTruthTests(unittest.TestCase):
    def setUp(self):
        self.store = _Store({"theme": "Cyan"})
        patcher = mock.patch.object(
            aps, "_qsettings", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_calendar_quiet_partial_write_rolls_back(self):
        old = config.calendar_quiet_enabled
        self.addCleanup(
            setattr, config, "calendar_quiet_enabled", old)
        self.store.data["quiet/calendar_quiet_enabled"] = old
        wanted = "off" if old else "on"
        with mock.patch.object(
                aps, "_save_env",
                side_effect=OSError("disk full")):
            text = str(aps.set_setting("calendar_quiet", wanted))
        self.assertIn("nothing was", text)
        self.assertEqual(config.calendar_quiet_enabled, old)
        self.assertEqual(
            self.store.data["quiet/calendar_quiet_enabled"], old)

    def test_cloud_provider_partial_write_rolls_back(self):
        old_engine = config.brain_engine
        old_provider = config.cloud_provider
        self.addCleanup(setattr, config, "brain_engine",
                        old_engine)
        self.addCleanup(setattr, config, "cloud_provider",
                        old_provider)
        config.brain_engine = "local"
        config.cloud_provider = "gemini"
        saved = []

        def save(key, value):
            saved.append((key, value))
            if key == "BRAIN_ENGINE" and value == "gemini":
                raise OSError("disk full")

        with mock.patch.object(aps, "_save_env", save), \
                mock.patch.object(
                    aps, "_cloud_provider_key_refusal",
                    return_value=None):
            text = str(aps.set_setting("cloud_provider", "Claude"))
        self.assertIn("nothing was", text)
        self.assertEqual(config.brain_engine, "local")
        self.assertEqual(config.cloud_provider, "gemini")
        self.assertIn(("CLOUD_PROVIDER", "gemini"), saved)

    def test_cap_panel_shapes_bounded(self):
        field = aps._CAP_PROVIDERS["openai_cap"][2]
        old = getattr(config, field)
        self.addCleanup(setattr, config, field, old)
        setattr(config, field, True)
        self.assertEqual(aps._current("openai_cap"), "no cap set")
        setattr(config, field, 1e30)
        shown = aps._current("openai_cap")
        self.assertLessEqual(len(shown), 12)
        self.assertEqual(aps._cap_text(True), "no cap set")

    def test_wrapper_never_echoes_none(self):
        seq = [RuntimeError("boom"), "Rose"]

        def current(key):
            item = seq.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        with mock.patch.object(aps, "_current", current), \
                mock.patch.object(
                    aps, "_set_setting_apply",
                    side_effect=RuntimeError("disk")):
            text = aps.set_setting("theme", "Rose")
        self.assertNotIn("None", text)
        self.assertIn("as it was", text)


class RouteMatchingTests(unittest.TestCase):
    def test_please_forms(self):
        self.assertEqual(aps._canonical_key("theme please"),
                         "theme")
        self.assertEqual(aps._canonical_key("please theme"),
                         "theme")
        self.assertEqual(
            aps._canonical_key("my theme please"), "theme")
        self.assertTrue(aps._parse_bool("please on"))
        self.assertTrue(aps._parse_bool("turn on please"))
        self.assertFalse(aps._parse_bool("switch it off please"))

    def test_spoken_amounts_and_times(self):
        self.assertEqual(
            aps.parse_dollars("ten dollars and fifty cents"),
            10.5)
        self.assertEqual(
            aps.parse_dollars("10 dollars 50 cents"), 10.5)
        self.assertEqual(
            aps.parse_dollars("a hundred dollars"), 100.0)
        self.assertEqual(
            aps.parse_dollars("hundred dollars"), 100.0)
        self.assertEqual(aps.parse_dollars("a dollar"), 1.0)
        self.assertEqual(
            aps.parse_dollars("10 dollars please"), 10.0)
        self.assertEqual(aps._parse_briefing_time("8 a.m."),
                         "08:00")
        self.assertEqual(aps._parse_briefing_time("8 o'clock"),
                         "08:00")
        self.assertEqual(aps._parse_briefing_time("noon"),
                         "12:00")
        self.assertEqual(aps._parse_briefing_time("midnight"),
                         "00:00")
        self.assertEqual(
            aps._parse_briefing_time("eight thirty am"), "08:30")
        self.assertEqual(aps._parse_briefing_time("8 at night"),
                         "20:00")


if __name__ == "__main__":
    unittest.main()
