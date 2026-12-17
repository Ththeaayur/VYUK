from __future__ import annotations

import json
import math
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
if "voice_assistant" not in sys.modules:
    _package = types.ModuleType("voice_assistant")
    _package.__path__ = [str(ROOT)]
    sys.modules["voice_assistant"] = _package

from voice_assistant.core import settings_portability as sp


class FakeStore:
    def __init__(self, data=None):
        self.d = dict(data or {})
        self.synced = 0
        self.fail_on = None

    def allKeys(self):
        return list(self.d)

    def value(self, key):
        return self.d.get(key)

    def setValue(self, key, value):
        if key == self.fail_on:
            raise RuntimeError("store refused the write")
        self.d[key] = value

    def remove(self, key):
        self.d.pop(key, None)

    def sync(self):
        self.synced += 1

    def clear(self):
        self.d.clear()


class ExportTests(unittest.TestCase):
    def test_secrets_drafts_state_and_consent_never_export(self):
        store = FakeStore({
            "theme": "Cyan",
            "sounds_enabled": False,
            "appearance/font_scale": 1.25,
            "skills/pinned": ["a", "b"],
            "chat/composer_draft": "my bank password is hunter2",
            "chat/last_seen_id": 42,
            "learning/seen_ids": [1, 2],
            "geometry": object(),
            "suggestions/auto_act": True,
            "telemetry/enabled": True,
            "privacy/continuous_display_choice": '{"choice": "always"}',
            "onboarded": True,
            "firstrun/stage/permissions": "done",
            "provider/config": {"api_key": "sk-SECRET"},
            "auth/session": "abc123",
            "voice/pin": "2468",
            "webhook/url": "https://hooks.example/SECRET",
            "api_key": "sk-SECRET",
            "some/unknown_choice": "x",
        })
        out, skipped = sp.exportable_settings(store)
        self.assertEqual(out, {
            "theme": "Cyan",
            "sounds_enabled": False,
            "appearance/font_scale": 1.25,
            "skills/pinned": ["a", "b"],
        })
        blob = json.dumps(out)
        self.assertNotIn("hunter2", blob)
        self.assertNotIn("sk-SECRET", blob)
        self.assertNotIn("2468", blob)
        self.assertIn("chat/composer_draft", skipped["state_or_consent"])
        self.assertIn("auth/session", skipped["secret"])
        self.assertIn("some/unknown_choice", skipped["unknown"])

    def test_unexportable_values_are_held_not_stringified(self):
        store = FakeStore({
            "theme": "Cyan",
            "appearance/font_scale": float("nan"),
            "sounds_volume": float("inf"),
            "skills/pinned": [{"nested": 1}],
        })
        out, skipped = sp.exportable_settings(store)
        self.assertEqual(out, {"theme": "Cyan"})
        self.assertEqual(
            sorted(skipped["unexportable"]),
            ["appearance/font_scale", "skills/pinned", "sounds_volume"])

    def test_export_file_is_strict_json_and_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "vyuk-settings.json")
            pathlib.Path(path).write_text("previous", encoding="utf-8")
            with self.assertRaises(ValueError):
                sp.write_export_file(path, {"settings": {"x": math.nan}})
            self.assertEqual(
                pathlib.Path(path).read_text(encoding="utf-8"), "previous")
            sp.write_export_file(
                path, {"app": "VYUK", "settings": {"theme": "Cyan"}})
            payload = json.loads(
                pathlib.Path(path).read_text(encoding="utf-8"),
                parse_constant=lambda name: (_ for _ in ()).throw(
                    ValueError(name)))
            self.assertEqual(payload["settings"], {"theme": "Cyan"})
            self.assertEqual(os.listdir(tmp), ["vyuk-settings.json"])


class ImportPlanTests(unittest.TestCase):
    def test_hostile_file_cannot_grant_consent_or_pollute(self):
        planned, skipped = sp.plan_import({
            "theme": "Red",
            "suggestions/auto_act": True,
            "suggestions/auto_act_download_open": True,
            "privacy/continuous_display_choice": '{"choice": "always"}',
            "telemetry/enabled": True,
            "watchers/clipboard": True,
            "presence/connect_on_launch": True,
            "onboarded": True,
            "firstrun/stage/permissions": "done",
            "chat/composer_draft": "injected draft",
            "unknown/thing": "x",
            "api_key": "sk-x",
            "auth/session": "stolen",
            "": "v",
            "Theme": "Blue",
        })
        self.assertEqual(planned, {"theme": "Red"})
        self.assertIn("suggestions/auto_act", skipped["state_or_consent"])
        self.assertIn("telemetry/enabled", skipped["state_or_consent"])
        self.assertIn("unknown/thing", skipped["unknown"])
        self.assertIn("api_key", skipped["secret"])
        self.assertIn("Theme", skipped["unknown"])

    def test_wrong_shapes_are_invalid_not_applied(self):
        planned, skipped = sp.plan_import({
            "theme": {"nested": 1},
            "appearance/font_scale": "huge",
            "sounds_enabled": "maybe",
            "pulse/refresh_ms": 12.5,
            "skills/pinned": "not-a-list",
            "home/city": "x" * (sp.MAX_STRING_CHARS + 1),
            "orb_style": "Aura",
        })
        self.assertEqual(planned, {"orb_style": "Aura"})
        self.assertEqual(len(skipped["invalid"]), 6)

    def test_older_string_shapes_coerce_and_ranges_clamp(self):
        planned, skipped = sp.plan_import({
            "sounds_enabled": "false",
            "appearance/font_scale": "99",
            "sounds_volume": "-3",
            "pulse/refresh_ms": "50",
            "voice/briefing_speed": 2,
            "theme": 7,
        })
        self.assertEqual(skipped["invalid"], [])
        self.assertEqual(planned["sounds_enabled"], False)
        self.assertEqual(planned["appearance/font_scale"], 3.0)
        self.assertEqual(planned["sounds_volume"], 0.0)
        self.assertEqual(planned["pulse/refresh_ms"], 100)
        self.assertEqual(planned["voice/briefing_speed"], 2.0)
        self.assertEqual(planned["theme"], "7")

    def test_round_trip_exact_for_travelling_choices(self):
        original = {
            "theme": "Violet",
            "orb_style": "Aura",
            "sounds_enabled": False,
            "appearance/font_scale": 1.25,
            "sounds_volume": 0.75,
            "skills/pinned": ["notes", "music"],
            "home/city": "Pune",
            "presence/briefing_time": "07:30",
            "pulse/refresh_ms": 2000,
        }
        exported, _ = sp.exportable_settings(FakeStore(original))
        incoming = sp.parse_import_payload(
            json.dumps({"app": "VYUK", "version": "1.0.0",
                        "settings": exported}).encode("utf-8"),
            "1.0.0")
        planned, skipped = sp.plan_import(incoming)
        self.assertEqual(planned, original)
        self.assertEqual(sum(len(v) for v in skipped.values()), 0)


class ParseTests(unittest.TestCase):
    def _raw(self, payload):
        return json.dumps(payload).encode("utf-8")

    def test_other_app_and_newer_major_refused(self):
        with self.assertRaises(ValueError):
            sp.parse_import_payload(
                self._raw({"app": "EVIL", "settings": {}}), "1.0.0")
        with self.assertRaises(ValueError):
            sp.parse_import_payload(
                self._raw({"app": "VYUK", "version": "99.0",
                           "settings": {}}), "1.0.0")

    def test_older_and_unversioned_shapes_accepted(self):
        self.assertEqual(
            sp.parse_import_payload(
                self._raw({"settings": {"theme": "Red"}}), "1.0.0"),
            {"theme": "Red"})
        self.assertEqual(
            sp.parse_import_payload(
                self._raw({"app": "VYUK", "version": "0.9",
                           "settings": {"theme": "Red"}}), "1.0.0"),
            {"theme": "Red"})

    def test_duplicates_nan_oversize_and_non_object_refused(self):
        with self.assertRaises(ValueError):
            sp.parse_import_payload(
                b'{"app": "VYUK", "settings": {"theme": "Red",'
                b' "theme": "Blue"}}', "1.0.0")
        with self.assertRaises(ValueError):
            sp.parse_import_payload(
                b'{"app": "VYUK", "settings":'
                b' {"appearance/font_scale": NaN}}', "1.0.0")
        with self.assertRaises(ValueError):
            sp.parse_import_payload(
                b"x" * (sp.MAX_IMPORT_BYTES + 1), "1.0.0")
        with self.assertRaises(ValueError):
            sp.parse_import_payload(
                self._raw({"app": "VYUK", "settings": [1, 2]}), "1.0.0")
        with self.assertRaises(ValueError):
            sp.parse_import_payload(b"\xff\xfe{}", "1.0.0")


class ApplyTests(unittest.TestCase):
    def test_mid_apply_failure_rolls_everything_back(self):
        store = FakeStore({"theme": "Cyan", "orb_style": "Aura"})
        store.fail_on = "orb_style"
        with self.assertRaises(RuntimeError):
            sp.apply_import(store, {"theme": "Red",
                                    "orb_style": "Halo",
                                    "home/city": "Pune"})
        self.assertEqual(
            store.d, {"theme": "Cyan", "orb_style": "Aura"})


class GuiMixinTests(unittest.TestCase):
    def _host(self, data):
        from gui.window_shell_settingsio import ShellSettingsIOMixin

        class Host(ShellSettingsIOMixin):
            pass

        host = Host()
        host.settings = FakeStore(data)
        host.note = None
        host._settings_file_note = lambda text: setattr(host, "note", text)
        return host

    def test_import_note_names_what_was_held_back(self):
        import gui.window_shell_settingsio as module

        host = self._host({"theme": "Cyan"})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "settings.json")
            pathlib.Path(path).write_text(json.dumps({
                "app": "VYUK", "version": "1.0.0",
                "settings": {
                    "theme": "Red",
                    "suggestions/auto_act": True,
                    "api_key": "sk-x",
                    "unknown/thing": 1,
                    "appearance/font_scale": "huge",
                }}), encoding="utf-8")
            with mock.patch.object(
                    module.HudDialog, "pick_file",
                    staticmethod(lambda *a, **k: path)):
                host._import_settings()
        self.assertEqual(host.settings.d, {"theme": "Red"})
        self.assertIn("Imported 1 settings", host.note)
        self.assertIn("must be made on this PC", host.note)
        self.assertIn("secret-shaped", host.note)
        self.assertIn("does not know", host.note)
        self.assertIn("wrong shape", host.note)

    def test_export_note_names_held_entries(self):
        import gui.window_shell_settingsio as module

        host = self._host({"theme": "Cyan",
                           "chat/composer_draft": "secret draft"})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "vyuk-settings.json")
            with mock.patch.object(
                    module.HudDialog, "pick_file",
                    staticmethod(lambda *a, **k: path)):
                host._export_settings()
            payload = json.loads(
                pathlib.Path(path).read_text(encoding="utf-8"))
        self.assertEqual(payload["settings"], {"theme": "Cyan"})
        self.assertIn("stayed behind", host.note)


class DoctorResetTests(unittest.TestCase):
    def test_reset_syncs_and_names_what_stays(self):
        from PySide6.QtWidgets import QApplication, QDialog
        QApplication.instance() or QApplication([])
        import gui.window_pages_system as module

        class FakeSignal:
            def connect(self, _fn):
                pass

        class FakeDialog:
            def __init__(self, _parent):
                self.finished = FakeSignal()

            def exec(self):
                return QDialog.DialogCode.Accepted

            def deleteLater(self):
                pass

        class FakeLabel:
            def __init__(self):
                self.text = ""

            def setText(self, text):
                self.text = text

        host = types.SimpleNamespace(
            settings=FakeStore({"theme": "Red", "onboarded": True}),
            _w10_doctor_status=FakeLabel())
        with mock.patch.object(module, "_TypedConfirmDialog", FakeDialog):
            module.PagesSystemMixin._w10_doctor_reset(host)
        self.assertEqual(host.settings.d, {})
        self.assertEqual(host.settings.synced, 1)
        self.assertIn("voice, language and brain choices stay",
                      host._w10_doctor_status.text)

    def test_reset_dialog_names_env_contents_honestly(self):
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])
        from gui.window_pages_system import _TypedConfirmDialog

        dialog = _TypedConfirmDialog()
        self.addCleanup(dialog.deleteLater)
        texts = [label.text() for label in dialog.findChildren(
            __import__("PySide6.QtWidgets", fromlist=["QLabel"]).QLabel)]
        joined = " ".join(texts)
        self.assertIn("voice, language", joined)
        self.assertNotIn(".env (keys)", joined)


if __name__ == "__main__":
    unittest.main()
