import os
import pathlib
import sys
import tempfile
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import config_spec as cs

_TREE = pathlib.Path(__file__).resolve().parent.parent
if "voice_assistant" not in sys.modules:
    _pkg = types.ModuleType("voice_assistant")
    _pkg.__path__ = [str(_TREE)]
    sys.modules["voice_assistant"] = _pkg
if "voice_assistant.core" not in sys.modules:
    _core = types.ModuleType("voice_assistant.core")
    _core.__path__ = [str(_TREE / "core")]
    sys.modules["voice_assistant.core"] = _core

try:
    from PySide6.QtWidgets import QApplication

    _APP = QApplication.instance() or QApplication([])
    _QT = True
except Exception:
    _QT = False


def _env_alt(name, key):
    typ = cs._field_type(name)
    default = cs.field_default(name)
    bounds = cs._field_bounds(name)
    if typ is bool:
        return ("false" if default else "true"), not default
    if typ is int:
        value = default + 1
        if bounds and value > bounds[1]:
            value = default - 1
        return str(value), value
    if typ is float:
        value = default + 0.1
        if bounds and value > bounds[1]:
            value = default - 0.1
        return repr(value), value
    if typ is str:
        return "zzz_alt_value", "zzz_alt_value"
    args = getattr(typ, "__args__", ())
    if int in args:
        value = int(bounds[0]) + 1 if bounds else 7
        return str(value), value
    if float in args:
        value = float(bounds[0]) + 0.5 if bounds else 7.5
        return repr(value), value
    return None, None


class EnvRoundTripTests(unittest.TestCase):
    def test_every_env_setting_round_trips(self):
        self.assertEqual(len(cs.ENV_KEY_FOR_FIELD), 132)
        for name, key in cs.ENV_KEY_FOR_FIELD.items():
            raw, expected = _env_alt(name, key)
            if raw is None:
                continue
            with self.subTest(key=key):
                spec = cs.build_spec({key: raw})
                self.assertEqual(getattr(spec, name), expected)
                self.assertEqual(cs.env(key, {key: raw}), expected)

    def test_every_env_setting_defaults_when_unset(self):
        spec = cs.build_spec({})
        for name in cs.ENV_KEY_FOR_FIELD:
            with self.subTest(name=name):
                self.assertEqual(getattr(spec, name),
                                 cs.field_default(name))

    def test_garbage_heals_for_typed_fields(self):
        for name, key in cs.ENV_KEY_FOR_FIELD.items():
            typ = cs._field_type(name)
            if typ is str:
                continue
            with self.subTest(key=key):
                spec = cs.build_spec({key: "!!garbage!!"})
                self.assertEqual(getattr(spec, name),
                                 cs.field_default(name))
                diags = [d for d in cs.spec_diagnostics()
                         if d["env_key"] == key]
                self.assertEqual(len(diags), 1)

    def test_non_finite_floats_heal_with_diagnostic(self):
        for raw in ("nan", "inf", "-inf", "NaN", "Infinity"):
            with self.subTest(raw=raw):
                spec = cs.build_spec({"KOKORO_SPEED": raw})
                self.assertEqual(spec.kokoro_speed,
                                 cs.field_default("kokoro_speed"))
                self.assertTrue(cs.spec_diagnostics())
                spec = cs.build_spec({"OPENAI_MONTHLY_CAP_USD": raw})
                self.assertIsNone(spec.openai_monthly_cap_usd)

    def test_out_of_range_heals_with_diagnostic(self):
        cases = {
            "BROWSER_DEBUG_PORT": "99999",
            "SAMPLE_RATE_IN": "0",
            "KOKORO_SPEED": "-5",
            "MIC_GAIN": "-1",
            "CLOUD_TOOL_ROUNDS": "0",
            "TOOL_CALL_BUDGET_PER_MINUTE": "-10",
            "OPENAI_MONTHLY_CAP_USD": "-50",
            "LLM_N_CTX": "0",
        }
        for key, raw in cases.items():
            name = cs.FIELD_FOR_ENV_KEY[key]
            with self.subTest(key=key):
                spec = cs.build_spec({key: raw})
                self.assertEqual(getattr(spec, name),
                                 cs.field_default(name))
                diags = [d for d in cs.spec_diagnostics()
                         if d["env_key"] == key]
                self.assertEqual(len(diags), 1)
                self.assertIn("range", diags[0]["reason"])

    def test_range_boundaries_accepted(self):
        for name, key in cs.ENV_KEY_FOR_FIELD.items():
            bounds = cs._field_bounds(name)
            if bounds is None:
                continue
            for edge in bounds:
                with self.subTest(key=key, edge=edge):
                    spec = cs.build_spec({key: repr(edge)})
                    self.assertEqual(getattr(spec, name), edge)


@unittest.skipUnless(_QT, "Qt only: PySide6 unavailable")
class QSettingsRoundTripTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "nova.conf")

    def tearDown(self):
        self._tmp.cleanup()

    def _store(self):
        return cs.qsettings_store(self.path)

    def test_every_qsettings_setting_round_trips_and_resets(self):
        self.assertEqual(len(cs.QSETTINGS_FIELDS), 114)
        for name, key, typ, default in cs.QSETTINGS_FIELDS:
            with self.subTest(key=key):
                self.assertEqual(
                    cs.qsettings_get(key, settings=self._store()),
                    default)
                if typ is bool:
                    value = not default
                elif typ is int:
                    bounds = cs._QSETTINGS_RANGES.get(key)
                    value = (default or 0) + 7
                    if bounds and value > bounds[1]:
                        value = int(bounds[0]) + 1
                elif typ is float:
                    bounds = cs._QSETTINGS_RANGES.get(key)
                    value = (default or 0.0) + 0.25
                    if bounds and value > bounds[1]:
                        value = float(bounds[0]) + 0.25
                elif typ is str:
                    value = "zzz_alt_value"
                elif typ is list:
                    value = ["a", "b"]
                else:
                    continue
                cs.qsettings_set(key, value, settings=self._store())
                self.assertEqual(
                    cs.qsettings_get(key, settings=self._store()),
                    value)
                cs.qsettings_remove(key, settings=self._store())
                self.assertEqual(
                    cs.qsettings_get(key, settings=self._store()),
                    default)

    def test_garbage_raw_heals_for_typed_fields(self):
        for name, key, typ, default in cs.QSETTINGS_FIELDS:
            if typ not in (bool, int, float):
                continue
            with self.subTest(key=key):
                store = self._store()
                store.setValue(key, "!!garbage!!")
                store.sync()
                self.assertEqual(
                    cs.qsettings_get(key, settings=self._store()),
                    default)
                cs.qsettings_remove(key, settings=self._store())

    def test_out_of_range_raw_heals(self):
        cases = {
            "appearance/font_scale": ("1000", 1.0),
            "sounds_volume": ("5", 0.5),
            "voice/briefing_speed": ("-2", 1.0),
            "pulse/refresh_ms": ("0", 1000),
        }
        for key, (raw, default) in cases.items():
            with self.subTest(key=key):
                store = self._store()
                store.setValue(key, raw)
                store.sync()
                self.assertEqual(
                    cs.qsettings_get(key, settings=self._store()),
                    default)
                cs.qsettings_remove(key, settings=self._store())


@unittest.skipUnless(_QT, "Qt only: PySide6 unavailable")
class DensityAgreementTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "nova.conf")

    def tearDown(self):
        self._tmp.cleanup()

    def test_gui_write_is_what_schema_reads(self):
        from core import settings_schema as schema
        from core import w9_wiring_chat as w9

        store = cs.qsettings_store(self.path)
        cs.qsettings_set("appearance/density", "compact",
                         settings=store)
        wrapped = w9.settings_store(store)
        self.assertEqual(wrapped.read("density"), "compact")
        self.assertEqual(schema.FIELD_SPECS["density"][3],
                         "appearance/density")
        cs.qsettings_set("appearance/density", "comfortable",
                         settings=store)
        self.assertEqual(wrapped.read("density"), "comfortable")

    def test_legacy_density_migrates_and_reset_clears_both(self):
        from core import w9_wiring_chat as w9

        store = cs.qsettings_store(self.path)
        cs.qsettings_set("density", "compact", settings=store)
        wrapped = w9.settings_store(store)
        self.assertEqual(w9.migrate_settings_store(wrapped),
                         ["density"])
        self.assertEqual(wrapped.read("density"), "compact")
        w9.reset_settings_row(wrapped, "density")
        self.assertFalse(cs.qsettings_contains(
            "density", settings=store))
        self.assertFalse(cs.qsettings_contains(
            "appearance/density", settings=store))
        self.assertEqual(wrapped.read("density"), "comfortable")


class VoiceApplyHonestyTests(unittest.TestCase):
    def test_live_notes_do_not_claim_restart(self):
        from core import app_settings

        for key in ("theme", "orb", "earcons", "suggestions"):
            with self.subTest(key=key):
                self.assertIn("no restart", app_settings.SETTINGS[key][1])

    def test_live_keys_cover_voice_qsettings_writes(self):
        from core import app_settings

        for key in ("theme", "orb_style", "sounds_enabled",
                    "suggestions/enabled"):
            self.assertIn(key, app_settings._LIVE_KEYS)


@unittest.skipUnless(_QT, "Qt only: PySide6 unavailable")
class WindowDispatchTests(unittest.TestCase):
    def test_handler_applies_earcons_suggestions_orb(self):
        from core.state_bus import SettingsChanged
        from gui.window_services_trust import ServicesTrustMixin

        calls = []

        class _Earcons:
            def set_enabled(self, value):
                calls.append(("earcons", value))

        class _Viz:
            def set_orb_style(self, value):
                calls.append(("orb", value))

        class _Stub(ServicesTrustMixin):
            earcons = _Earcons()
            visualizer = _Viz()
            mini_orb = None
            chk_sounds = None

            def _apply_suggestion_settings(self):
                calls.append(("suggestions", None))

            def _apply_appearance(self):
                calls.append(("appearance", None))

        stub = _Stub()
        stub._on_settings_changed(
            SettingsChanged(key="sounds_enabled", value=False))
        stub._on_settings_changed(
            SettingsChanged(key="suggestions/enabled", value=False))
        stub._on_settings_changed(
            SettingsChanged(key="orb_style", value="Aura"))
        stub._on_settings_changed(
            SettingsChanged(key="theme", value="Cyan"))
        self.assertEqual(calls, [("earcons", False),
                                 ("suggestions", None),
                                 ("orb", "Aura"),
                                 ("appearance", None)])


if __name__ == "__main__":
    unittest.main()
