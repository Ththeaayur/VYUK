import time
import unittest
from unittest import mock

from core import app_settings as aps
from core import config_spec as cs
from core import settings_schema as sch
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


class RouteHijackTests(unittest.TestCase):
    def setUp(self):
        sv.reset_for_tests()
        self.store = _Store({"theme": "Cyan"})
        patcher = mock.patch.object(
            aps, "_qsettings", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(sv.reset_for_tests)

    def test_negated_deny_verbs_do_not_deny(self):
        for text in ("don't revoke", "do not deny",
                     "never disable", "not revoked"):
            self.assertIsNone(sv._direction(text), text)
        self.assertEqual(sv._direction("revoke it"), "deny")
        self.assertEqual(sv._direction("don't turn it on"), "deny")

    def test_known_setting_value_cannot_hijack_route(self):
        for value in ("everything off", "everything", "wipe",
                      "connect", "api key"):
            routed = sv.route_voice_settings_request("theme", value)
            self.assertEqual(routed["kind"], "class_b", value)
            self.assertNotIn("proposal", routed)
        routed = sv.route_voice_settings_request("everything", "off")
        self.assertEqual(routed["kind"], "deny_all")
        routed = sv.route_voice_settings_request(
            "cloud brain", "add a key")
        self.assertEqual(routed["kind"], "class_c")

    def test_non_finite_expiry_never_live(self):
        for stamp in (float("nan"), float("inf")):
            sv._PENDING = {"id": "x", "key": "theme",
                           "label": "Theme", "old": "Cyan",
                           "new": "Rose", "expires_at": stamp}
            self.assertIsNone(sv.pending_proposal())
            sv._LAST_CHANGE = {"key": "theme", "label": "Theme",
                               "old": "Cyan", "new": "Rose",
                               "expires_at": stamp}
            self.assertIsNone(sv.undo_available())
            sv._GUI_ACTION.clear()
            sv._GUI_ACTION.update(action="open_connect",
                                  expires_at=stamp)
            self.assertIsNone(sv.pending_gui_action())
        sv.reset_for_tests()


class PersistenceHonestyTests(unittest.TestCase):
    def setUp(self):
        self.store = _Store({"theme": "Cyan"})
        patcher = mock.patch.object(
            aps, "_qsettings", return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_env_save_failure_named_session_only(self):
        old = config.voice_name
        self.addCleanup(setattr, config, "voice_name", old)
        wanted = "Aoede" if old != "Aoede" else "Charon"
        with mock.patch.object(
                aps, "_save_env",
                side_effect=OSError("disk full")):
            text = str(aps.set_setting("live_voice", wanted))
        self.assertIn("session only", text)
        self.assertIn("saving it failed", text)
        self.assertEqual(config.voice_name, wanted)

    def test_qsettings_save_failure_nothing_changed(self):
        with mock.patch.object(
                aps, "_qs_set",
                side_effect=RuntimeError("read only")):
            text = str(aps.set_setting("theme", "Rose"))
        self.assertIn("Couldn't save", text)
        self.assertIn("nothing was changed", text)
        self.assertEqual(self.store.data["theme"], "Cyan")

    def test_panel_survives_one_unreadable_setting(self):
        real = aps._current

        def flaky(key):
            if key == "theme":
                raise RuntimeError("boom")
            return real(key)

        with mock.patch.object(aps, "_current", flaky):
            panel = aps.get_settings()
            single = aps.get_settings("theme")
        self.assertIn("theme (Theme (her colours)): unavailable",
                      panel)
        self.assertIn("orb (Orb style):", panel)
        self.assertIn("unavailable", single)

    def test_current_echo_cleaned_and_bounded(self):
        old = config.voice_name
        self.addCleanup(setattr, config, "voice_name", old)
        config.voice_name = "Evil\n- theme: hacked \u202e" + "x" * 500
        shown = aps._current("live_voice")
        self.assertNotIn("\n", shown)
        self.assertNotIn("\u202e", shown)
        self.assertLessEqual(len(shown), 80)
        text = aps.app_settings("y\n" * 500)
        self.assertNotIn("\n", text)
        self.assertLess(len(text), 220)


class RouteMatchingTests(unittest.TestCase):
    def test_canonical_punctuation_prefix_plural(self):
        self.assertEqual(aps._canonical_key("theme."), "theme")
        self.assertEqual(aps._canonical_key("the theme"), "theme")
        self.assertEqual(aps._canonical_key("my themes"), "theme")
        self.assertEqual(aps._canonical_key("earcon"), "earcons")
        self.assertEqual(aps._canonical_key("private mode!"),
                         "private_mode")

    def test_exclusion_spelling_variants(self):
        for raw in ("api-key", "api  key", "passwords", "tokens",
                    "permissions", "chrome-attach"):
            self.assertTrue(aps._is_excluded(raw), raw)
        self.assertFalse(aps._is_excluded("clock"))
        self.assertFalse(aps._is_excluded("theme"))

    def test_bool_time_and_dollar_phrasings(self):
        self.assertTrue(aps._parse_bool("turn on"))
        self.assertFalse(aps._parse_bool("switch it off"))
        self.assertTrue(aps._parse_bool("on please"))
        self.assertEqual(aps._parse_briefing_time("8.30 am"),
                         "08:30")
        self.assertEqual(
            aps._parse_briefing_time("8 in the morning"), "08:00")
        self.assertEqual(
            aps._parse_briefing_time("8 in the evening"), "20:00")
        self.assertEqual(aps.parse_dollars("one thousand dollars"),
                         1000.0)
        self.assertEqual(aps.parse_dollars("fifty cents"), 0.5)
        self.assertEqual(aps.parse_dollars("25 cents"), 0.25)


class StoredShapeTests(unittest.TestCase):
    def test_mutable_defaults_not_shared(self):
        first = cs.qsettings_defaults()
        first["learning/seen_ids"].append("polluted")
        self.assertEqual(
            cs.qsettings_defaults()["learning/seen_ids"], [])
        got = cs.qsettings_get("learning/seen_ids",
                               settings=_Store())
        got.append("polluted")
        self.assertEqual(
            cs.qsettings_get("learning/seen_ids",
                             settings=_Store()), [])

    def test_ascii_numeric_and_bool_spellings(self):
        self.assertEqual(cs._qsettings_coerce("123", int, 0), 123)
        self.assertEqual(cs._qsettings_coerce("١٢٣", int, 0), 0)
        self.assertEqual(cs._qsettings_coerce("1_000", int, 0), 0)
        self.assertEqual(cs._qsettings_coerce("1.5", float, 0.0),
                         1.5)
        self.assertEqual(cs._qsettings_coerce("١.٥", float, 0.0),
                         0.0)
        self.assertEqual(cs._coerce("enabled", bool, False), True)
        self.assertEqual(cs._coerce("disabled", bool, True), False)
        self.assertEqual(cs._coerce("1_0", int, 7), 7)
        self.assertEqual(cs._coerce("1_0.5", float, 7.0), 7.0)
        with self.assertRaises(ValueError):
            cs._qsettings_coerce_for_write("١٢٣", int, "memory/section")

    def test_stored_str_and_list_shapes_heal(self):
        self.assertEqual(
            cs._qsettings_coerce("x" * 1000001, str, "d"), "d")
        self.assertEqual(
            cs._qsettings_coerce("a\u202eb", str, "d"), "d")
        self.assertEqual(
            cs._qsettings_coerce("line one\nline two", str, "d"),
            "line one\nline two")
        self.assertEqual(
            cs._qsettings_coerce(["a", 1], list, []), ["a", 1])
        self.assertEqual(
            cs._qsettings_coerce([{"action_id": "x",
                                   "label": "y\u202e"}], list, []),
            [])
        self.assertEqual(
            cs._qsettings_coerce([["nested"]], list, []), [])
        entries = [{"action_id": "x", "label": "y"}]
        got = cs._qsettings_coerce(entries, list, [])
        got[0]["label"] = "mutated"
        self.assertEqual(entries[0]["label"], "y")

    def test_schema_bidi_and_rollback_absent(self):
        with self.assertRaises(ValueError):
            sch.NovaSettingsData.model_validate(
                {"theme": "Cyan\u202e"})
        backing = _Store()
        store = sch.SettingsStore(backing)
        self.assertEqual(store.read("theme"), "Cyan")
        backing.data["theme"] = "Rose\u202e"
        self.assertEqual(store.read("theme"), "Cyan")
        backing.data.clear()

        def flaky(name, value):
            if name == "density":
                raise RuntimeError("disk full")
            return sch.SettingsStore.write(store, name, value)

        with mock.patch.object(store, "write", flaky):
            with self.assertRaises(RuntimeError):
                sch.apply_to_store(
                    store, {"theme": "Rose", "density": "compact"})
        self.assertEqual(backing.data, {})


if __name__ == "__main__":
    unittest.main()
