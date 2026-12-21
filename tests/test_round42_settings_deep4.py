import time
import unittest
from unittest import mock

from core import app_settings as aps
from core import config_spec as cs
from core import settings_schema as sch
from core import settings_search as ss
from core import settings_voice as sv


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


class RouteShapeTests(unittest.TestCase):
    def setUp(self):
        sv.reset_for_tests()

    def tearDown(self):
        sv.reset_for_tests()

    def test_non_text_route_never_raises(self):
        for setting, value in ((123, "on"), ("camera", 123),
                               (None, object())):
            routed = sv.route_voice_settings_request(setting, value)
            self.assertEqual(routed["kind"], "unknown")

    def test_substring_words_do_not_route(self):
        self.assertNotEqual(
            sv.route_voice_settings_request(
                "everything", "coffee")["kind"], "deny_all")
        self.assertNotEqual(
            sv.route_voice_settings_request(
                "screening", "on")["kind"], "class_a")
        self.assertNotEqual(
            sv.route_voice_settings_request(
                "theme", "wipeout")["kind"], "class_d")
        self.assertNotEqual(
            sv.route_voice_settings_request(
                "cloudy theme", "on")["kind"], "class_c")

    def test_direction_words_and_negation(self):
        self.assertIsNone(sv._direction("notebook"))
        self.assertIsNone(sv._direction("offline mode"))
        self.assertEqual(sv._direction("don't turn it on"), "deny")
        self.assertEqual(sv._direction("turn on, not off"), "grant")
        self.assertIsNone(sv._direction("on and off"))

    def test_everything_except_is_not_deny_all(self):
        routed = sv.route_voice_settings_request(
            "everything", "off except camera")
        self.assertEqual(routed["kind"], "blanket")

    def test_gui_action_validated_and_expires(self):
        sv.request_gui_action("delete_everything", card="x" * 200)
        self.assertIsNone(sv.pending_gui_action())
        sv.request_gui_action("open_settings", card=" Permissions ")
        self.assertEqual(sv.pending_gui_action()["card"],
                         "Permissions")
        sv._GUI_ACTION["expires_at"] = time.monotonic() - 1
        self.assertIsNone(sv.pending_gui_action())

    def test_permission_id_shapes_bounded(self):
        text = sv.grant_session_by_voice("x\n" * 100)
        self.assertNotIn("\n", text)
        self.assertLess(len(text), 160)
        self.assertIn("no permission", sv.revoke_session_by_voice(123))


class ProposalHonestyTests(unittest.TestCase):
    def setUp(self):
        sv.reset_for_tests()
        self.store = _Store({"theme": "Cyan"})
        patcher = mock.patch.object(
            aps, "_qsettings", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(sv.reset_for_tests)

    def test_proposal_expires(self):
        proposal, _message = sv.propose_setting_change(
            "theme", "Rose")
        self.assertIsNotNone(proposal)
        sv._PENDING["expires_at"] = time.monotonic() - 1
        self.assertIsNone(sv.pending_proposal())
        self.assertIn("no change waiting",
                      sv.confirm_proposal(proposal["id"]))
        self.assertEqual(self.store.data["theme"], "Cyan")

    def test_confirm_refuses_when_value_moved(self):
        proposal, _message = sv.propose_setting_change(
            "theme", "Rose")
        self.store.data["theme"] = "Mono"
        text = sv.confirm_proposal(proposal["id"])
        self.assertIn("didn't apply", text)
        self.assertIn("Mono", text)
        self.assertEqual(self.store.data["theme"], "Mono")
        self.assertIsNone(sv.undo_available())

    def test_deny_names_current_value(self):
        proposal, _message = sv.propose_setting_change(
            "theme", "Rose")
        self.store.data["theme"] = "Mono"
        self.assertIn("stays Mono",
                      sv.deny_proposal(proposal["id"]))

    def test_confirm_readback_failure_not_claimed_done(self):
        proposal, _message = sv.propose_setting_change(
            "theme", "Rose")
        with mock.patch.object(
                aps, "set_setting",
                return_value="theme was asked to change to Rose, "
                             "but it still reads Cyan - nothing "
                             "was changed."):
            text = sv.confirm_proposal(proposal["id"])
        self.assertIn("couldn't apply", text)
        self.assertIsNone(sv.undo_available())

    def test_confirm_session_only_named(self):
        proposal, _message = sv.propose_setting_change(
            "theme", "Rose")

        def apply(_key, _value):
            self.store.data["theme"] = "Rose"
            return "set for this session only - saving it failed"

        with mock.patch.object(aps, "set_setting", apply):
            text = sv.confirm_proposal(proposal["id"])
        self.assertIn("session only", text)
        self.assertIn("reverts on restart", text)


class StoredValueTests(unittest.TestCase):
    def test_garbled_theme_and_briefing_read_as_defaults(self):
        store = _Store({"theme": "Banana",
                        "presence/briefing_time": "99:99"})
        with mock.patch.object(aps, "_qsettings",
                               return_value=store):
            self.assertIn(aps._current("theme"), aps._themes())
            self.assertEqual(aps._current("briefing_time"),
                             "07:30")

    def test_exclusion_word_boundaries(self):
        self.assertFalse(aps._is_excluded("clock"))
        self.assertFalse(aps._is_excluded("telescope theme"))
        self.assertTrue(aps._is_excluded("lock"))
        self.assertTrue(aps._is_excluded("my api_key"))

    def test_cap_range_refused_and_cents_rounded(self):
        for value in ("$0.001", "$1000001", "1e30"):
            wanted, error = sv._validate_value("openai_cap", value)
            self.assertIsNone(wanted, value)
            self.assertIn("between", error)
        wanted, error = sv._validate_value("openai_cap", "$10.005")
        self.assertIsNone(error)
        self.assertIn(wanted, ("$10", "$10.01"))
        self.assertEqual(aps._cap_text(1000000), "$1000000")

    def test_value_echo_bounded(self):
        text = aps.set_setting("orb", "x\n" * 500)
        self.assertNotIn("\n", text)
        self.assertLess(len(text), 400)


class SchemaTests(unittest.TestCase):
    def test_model_validate_types(self):
        model = sch.NovaSettingsData.model_validate(
            {"sounds_enabled": "false", "theme": " Rose "})
        self.assertFalse(model.sounds_enabled)
        self.assertEqual(model.theme, "Rose")
        for data in (None, {"theme": 123},
                     {"sounds_enabled": "maybe"},
                     {"telemetry_enabled": "yes please"}):
            with self.assertRaises(ValueError):
                sch.NovaSettingsData.model_validate(data)

    def test_apply_unknown_and_bad_write_nothing(self):
        store = sch.SettingsStore(_Store())
        for model in ({"theme": "Rose", "nope": 1},
                      {"sounds_enabled": False, "theme": 123}):
            with self.assertRaises(ValueError):
                sch.apply_to_store(store, model)
            self.assertEqual(store.settings.data, {})

    def test_apply_rolls_back_on_write_failure(self):
        backing = _Store({"theme": "Cyan",
                          "sounds_enabled": True})
        store = sch.SettingsStore(backing)
        real_write = store.write

        def flaky(name, value):
            if name == "sounds_enabled":
                raise RuntimeError("disk full")
            return real_write(name, value)

        with mock.patch.object(store, "write", flaky):
            with self.assertRaises(RuntimeError):
                sch.apply_to_store(
                    store, {"theme": "Rose",
                            "sounds_enabled": False})
        self.assertEqual(backing.data["theme"], "Cyan")

    def test_rows_filter_and_modified_shapes(self):
        store = sch.SettingsStore(
            _Store({"sounds_enabled": 0, "theme": ""}))
        rows = sch.build_rows(store, 123)
        by_name = {row.name: row for row in rows}
        self.assertTrue(by_name["sounds_enabled"].modified)
        self.assertEqual(by_name["theme"].value,
                         by_name["theme"].default)


class WriteShapeTests(unittest.TestCase):
    def test_str_write_bounds_and_controls(self):
        for value in ("a\x00b", "a\x07b", "x" * 1000001,
                      "a\u202eb"):
            with self.assertRaises(ValueError):
                cs._qsettings_coerce_for_write(
                    value, str, "home/city")
        self.assertEqual(
            cs._qsettings_coerce_for_write(
                "line one\nline two", str, "chat/composer_draft"),
            "line one\nline two")

    def test_list_write_bounds_and_entries(self):
        for value in (["x"] * 10001, [True], [None],
                      [{"a": {"b": 1}}], [{"a": [1]}],
                      [{"a": True}], [{1: "a"}],
                      [float("inf")], ["x" * 10001]):
            with self.assertRaises(ValueError):
                cs._qsettings_coerce_for_write(
                    value, list, "skills/pinned")
        self.assertEqual(
            cs._qsettings_coerce_for_write(
                ["a", 1, 1.5], list, "skills/pinned"),
            ["a", 1, 1.5])
        self.assertEqual(
            cs._qsettings_coerce_for_write(
                [{"action_id": "page_home", "label": "Home"}],
                list, "palette/recent"),
            [{"action_id": "page_home", "label": "Home"}])

    def test_effect_line_title_shapes(self):
        self.assertEqual(ss.card_effect_line(" Appearance "),
                         ss.card_effect_line("Appearance"))
        self.assertEqual(ss.card_effect_line(123), "")
        self.assertEqual(ss.card_voice_line(None),
                         ss.card_voice_line(""))


if __name__ == "__main__":
    unittest.main()
