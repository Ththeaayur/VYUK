import math
import unittest

from core import app_settings as aps
from core import config_env
from core import config_spec as cs
from core import settings_portability as sp
from core import settings_voice as sv


class _Store:
    def __init__(self, data=None, sync_result=True, status_name="NoError"):
        self.data = dict(data or {})
        self.sync_result = sync_result
        self.status_name = status_name

    def allKeys(self):
        return list(self.data)

    def value(self, key, default=None):
        return self.data.get(key, default)

    def setValue(self, key, value):
        self.data[key] = value

    def remove(self, key):
        self.data.pop(key, None)

    def contains(self, key):
        return key in self.data

    def sync(self):
        return self.sync_result

    def status(self):
        class _Status:
            name = self.status_name
        return _Status()


class TestWriteCoercion(unittest.TestCase):
    def test_bool_write_refuses_non_bool_numbers(self):
        for value in (math.nan, math.inf, 0.5, 2, -1):
            with self.assertRaises(ValueError):
                cs._qsettings_coerce_for_write(
                    value, bool, "sounds_enabled")

    def test_int_write_refuses_truncation_and_huge(self):
        for value in (1.9, -1.9, math.inf, 10 ** 30, "1_000", "1.5"):
            with self.assertRaises(ValueError):
                cs._qsettings_coerce_for_write(
                    value, int, "pulse/refresh_ms")

    def test_out_of_range_write_refuses_instead_of_unreadable(self):
        for key, typ, value in (
                ("appearance/font_scale", float, 99.0),
                ("sounds_volume", float, -5.0),
                ("pulse/refresh_ms", int, 1),
                ("memory/section", int, 9)):
            with self.assertRaises(ValueError):
                cs._qsettings_coerce_for_write(value, typ, key)

    def test_str_and_list_write_refuse_wrong_shapes(self):
        with self.assertRaises(ValueError):
            cs._qsettings_coerce_for_write(["a"], str, "theme")
        with self.assertRaises(ValueError):
            cs._qsettings_coerce_for_write("abc", list, "skills/pinned")

    def test_read_coercion_shapes(self):
        self.assertIs(
            cs._qsettings_coerce(0.5, bool, True, "x"), True)
        self.assertIs(
            cs._qsettings_coerce(2, bool, False, "x"), False)
        self.assertEqual(
            cs._qsettings_coerce(1.9, int, 7, "x"), 7)
        self.assertEqual(
            cs._qsettings_coerce(True, float, 0.5, "x"), 0.5)
        self.assertEqual(
            cs._qsettings_coerce(math.nan, str, "d", "x"), "d")


class TestPortability(unittest.TestCase):
    def test_import_refuses_invalid_enum_and_format_values(self):
        planned, skipped = sp.plan_import({
            "theme": "Banana",
            "appearance/density": "huge",
            "motion/level": "banana",
            "presence/briefing_time": "99:99",
            "appearance/custom_hex": "red",
            "orb_style": "Reactor",
            "skills/view": "web",
            "home/city": "x" * 500,
        })
        self.assertEqual(planned, {})
        self.assertEqual(len(skipped["invalid"]), 8)

    def test_import_accepts_real_enum_values(self):
        planned, skipped = sp.plan_import({
            "theme": "Rose",
            "appearance/density": "compact",
            "presence/briefing_time": "08:30",
            "appearance/custom_hex": "#35D6FF",
            "skills/view": "galaxy",
        })
        self.assertEqual(len(planned), 5)
        self.assertEqual(skipped["invalid"], [])

    def test_watchers_never_travel(self):
        planned, skipped = sp.plan_import({
            "watchers/enabled": True,
            "watchers/foreground_app": True,
            "watchers/ambient_light": True,
        })
        self.assertEqual(planned, {})
        self.assertEqual(len(skipped["state_or_consent"]), 3)
        out, _ = sp.exportable_settings(_Store({
            "watchers/enabled": True, "theme": "Rose"}))
        self.assertEqual(out, {"theme": "Rose"})

    def test_export_coerces_or_skips_wrong_shapes(self):
        out, skipped = sp.exportable_settings(_Store({
            "theme": 123,
            "sounds_enabled": "false",
            "skills/pinned": ["a", 123],
            "memory/section": 3,
            "memory/view": "web",
        }))
        self.assertEqual(out, {"sounds_enabled": False})
        self.assertIn("theme", skipped["unexportable"])
        self.assertIn("skills/pinned", skipped["unexportable"])
        self.assertIn("memory/section", skipped["state_or_consent"])

    def test_apply_import_refuses_secret_consent_unknown(self):
        store = _Store({"theme": "Cyan"})
        for planned in ({"api_key": "SECRET"},
                        {"suggestions/auto_act": True},
                        {"unknown/x": 1},
                        {"theme": "Banana"}):
            with self.assertRaises(ValueError):
                sp.apply_import(store, planned)
        self.assertEqual(store.data, {"theme": "Cyan"})

    def test_apply_import_sync_failure_rolls_back(self):
        store = _Store({"theme": "Cyan"}, sync_result=False)
        with self.assertRaises(RuntimeError):
            sp.apply_import(store, {"theme": "Rose"})
        self.assertEqual(store.data, {"theme": "Cyan"})
        store = _Store({}, status_name="AccessError")
        with self.assertRaises(RuntimeError):
            sp.apply_import(store, {"theme": "Rose"})
        self.assertEqual(store.data, {})

    def test_import_changes_compares_coerced_current(self):
        changed, unchanged = sp.import_changes(
            _Store({"sounds_volume": "0.5",
                    "sounds_enabled": "false"}),
            {"sounds_volume": 0.5, "sounds_enabled": False})
        self.assertEqual(changed, [])
        self.assertEqual(len(unchanged), 2)


class TestAppSettingsShapes(unittest.TestCase):
    def test_non_string_shapes_refuse_plainly(self):
        self.assertIn("not text", aps.set_setting("theme", 123))
        self.assertIn("don't have", aps.set_setting(123, "x"))
        self.assertIn("don't have", aps.get_settings(123))
        self.assertIn("Unknown", aps.app_settings(123))
        proposal, message = sv.propose_setting_change(123, "on")
        self.assertIsNone(proposal)
        self.assertIn("don't have", message)

    def test_private_mode_voice_proposal_forms(self):
        sv.reset_for_tests()
        from core.config import config
        old = config.private_mode
        config.private_mode = False
        try:
            proposal, _message = sv.propose_setting_change(
                "private_mode", "on")
        finally:
            config.private_mode = old
            sv.reset_for_tests()
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal["key"], "private_mode")

    def test_calendar_quiet_reads_gate_truth(self):
        from core.config import config
        old = config.calendar_quiet_enabled
        config.calendar_quiet_enabled = False
        try:
            self.assertEqual(aps._current("calendar_quiet"), "off")
            config.calendar_quiet_enabled = "false"
            self.assertEqual(aps._current("calendar_quiet"), "off")
        finally:
            config.calendar_quiet_enabled = old

    def test_confirm_failure_keeps_proposal(self):
        sv.reset_for_tests()
        proposal, _ = sv.propose_setting_change("earcons", "off")
        if proposal is None:
            proposal, _ = sv.propose_setting_change("earcons", "on")
        self.assertIsNotNone(proposal)
        original = aps.set_setting

        def _boom(key, value):
            raise RuntimeError("disk full")

        aps.set_setting = _boom
        try:
            text = sv.confirm_proposal(proposal["id"])
        finally:
            aps.set_setting = original
        self.assertIn("couldn't apply", text)
        self.assertIsNotNone(sv.pending_proposal())
        sv.reset_for_tests()


class TestEnvAndRegistry(unittest.TestCase):
    def test_env_pair_validation(self):
        for key, value in (("A B", "x"), ("A=evil", "x"),
                           ("GOOD_KEY", 123), ("GOOD_KEY", " x"),
                           ("GOOD_KEY", '"x"')):
            with self.assertRaises(ValueError):
                config_env._validate_env_pair(key, value)
        config_env._validate_env_pair("GOOD_KEY", "plain value")

    def test_home_assistant_keys_are_known(self):
        self.assertIn("HOME_ASSISTANT_HOST",
                      config_env.KNOWN_ENV_KEYS)
        self.assertIn("HOME_ASSISTANT_ALLOWLIST",
                      config_env.KNOWN_ENV_KEYS)

    def test_memory_section_registered(self):
        self.assertIn("memory/section",
                      {k for _n, k, _t, _d in cs.QSETTINGS_FIELDS})
        store = _Store()
        cs.qsettings_set("memory/section", 3, settings=store)
        self.assertEqual(
            cs.qsettings_get("memory/section", settings=store), 3)


if __name__ == "__main__":
    unittest.main()
