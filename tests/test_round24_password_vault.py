import hashlib
import unittest
from unittest import mock

import core.skills_smart as smart
from core.skills_productivity2_convert_query import password_strength


class GeneratePasswordShapeTests(unittest.TestCase):
    def setUp(self):
        self.placed = []
        patcher = mock.patch.object(
            smart, "_write_clipboard",
            lambda text: self.placed.append(text) or True)
        patcher.start()
        self.addCleanup(patcher.stop)
        clear = mock.patch.object(
            smart, "_schedule_password_clear", lambda pw: False)
        clear.start()
        self.addCleanup(clear.stop)

    def test_broken_lengths_refuse_and_touch_nothing(self):
        for bad in (float("inf"), float("nan"), 16.9, True, "abc",
                    "16.5", object()):
            out = smart.generate_password(bad, True)
            self.assertIn("nothing was generated", out)
        self.assertEqual(self.placed, [])

    def test_digit_string_and_clamp_still_work(self):
        out = smart.generate_password("20", True)
        self.assertIn("20-character", out)
        self.assertEqual(len(self.placed[-1]), 20)
        out = smart.generate_password(4, True)
        self.assertIn("clamped", out)
        self.assertEqual(len(self.placed[-1]), 8)

    def test_symbols_shapes(self):
        out = smart.generate_password(16, None)
        self.assertTrue(any(not c.isalnum()
                            for c in self.placed[-1]))
        self.assertNotIn("no symbols", out)
        out = smart.generate_password(16, "false")
        self.assertIn("no symbols, as asked", out)
        self.assertTrue(self.placed[-1].isalnum())
        before = len(self.placed)
        out = smart.generate_password(16, "maybe")
        self.assertIn("nothing was generated", out)
        out = smart.generate_password(16, 0)
        self.assertIn("nothing was generated", out)
        self.assertEqual(len(self.placed), before)

    def test_password_never_in_result(self):
        out = smart.generate_password(24, True)
        self.assertNotIn(self.placed[-1], out)

    def test_clear_disclosed_when_not_clearable(self):
        out = smart.generate_password(16, True)
        self.assertIn("stays on the clipboard", out)

    def test_clear_disclosed_when_scheduled(self):
        with mock.patch.object(smart, "_schedule_password_clear",
                               lambda pw: True):
            out = smart.generate_password(16, True)
        self.assertIn("clear it from the clipboard", out)


class ClipboardClearTests(unittest.TestCase):
    def test_clears_only_when_still_the_password(self):
        import core.desktop.desktop_clipboard as clip

        cleared = []
        with mock.patch.object(
                clip, "read_clipboard_text_prefix",
                lambda n: "Secret123!"), mock.patch.object(
                clip, "clear_clipboard_formats",
                lambda: cleared.append(1) or True):
            self.assertTrue(
                smart._clear_clipboard_if_still("Secret123!"))
        self.assertEqual(cleared, [1])
        with mock.patch.object(
                clip, "read_clipboard_text_prefix",
                lambda n: "something else"), mock.patch.object(
                clip, "clear_clipboard_formats",
                lambda: cleared.append(1) or True):
            self.assertFalse(
                smart._clear_clipboard_if_still("Secret123!"))
        self.assertEqual(cleared, [1])


class PasswordStrengthTests(unittest.TestCase):
    def verdict(self, pw):
        return password_strength(pw).splitlines()[0]

    def test_common_variants_are_very_weak(self):
        for pw in ("Password123!", "P@ssw0rd", "qwerty123",
                   "admin123", "letmein123", "iloveyou2",
                   "Password123456789!"):
            self.assertIn("very weak", self.verdict(pw), pw)

    def test_year_penalty_named(self):
        out = password_strength("Summer2024!")
        self.assertIn("contains a year", out)

    def test_few_unique_characters_capped(self):
        self.assertIn("very weak",
                      self.verdict("aaaaaaaabbbbbbbb"))
        self.assertIn("very weak", self.verdict("x" * 500))

    def test_repeated_chunk_capped(self):
        out = self.verdict("aB3!xY9z" * 100)
        self.assertNotIn("excellent", out)

    def test_random_password_stays_excellent(self):
        self.assertIn("excellent",
                      self.verdict("Xk9#mQ2$vL8pR4nW"))

    def test_dictionary_word_note(self):
        out = password_strength("correcthorsebatterystaple")
        self.assertIn("dictionary words", out)

    def test_non_ascii_not_double_counted(self):
        out = password_strength("१२३४५६७८")
        self.assertIn("non-ASCII", out)
        self.assertNotIn("digits + symbols", out)
        self.assertIn("digits only", out)

    def test_exposure_wording_honest(self):
        out = password_strength("Xk9#mQ2$vL8pR4nW")
        self.assertNotIn("sent anywhere", out)
        self.assertIn("passed through this conversation", out)
        self.assertIn("exposed", password_strength(""))

    def test_password_not_echoed(self):
        pw = "Zq7!wobbleFence42"
        self.assertNotIn(pw, password_strength(pw))


class ProviderKeySaveTests(unittest.TestCase):
    def test_space_inside_key_refused(self):
        from core.config import save_provider_key

        res = save_provider_key("openai", "sk-abc def")
        self.assertFalse(res["ok"])
        self.assertIn("space", res["reason"])

    def test_overlong_key_refused(self):
        from core.config import save_provider_key

        res = save_provider_key("openai", "k" * 5000)
        self.assertFalse(res["ok"])
        self.assertIn("too long", res["reason"])

    def test_legacy_save_api_key_guards(self):
        from core.config import AppConfig

        cfg = AppConfig()
        with self.assertRaises(ValueError):
            cfg.save_api_key("abc def")
        with self.assertRaises(ValueError):
            cfg.save_api_key("   ")
        with self.assertRaises(ValueError):
            cfg.save_api_key(None)


class KeyTruthDigestTests(unittest.TestCase):
    def test_digest_attempt_matches_without_raw_key(self):
        import sys
        import types
        from pathlib import Path

        try:
            import PySide6  # noqa: F401
        except ImportError:
            self.skipTest("PySide6 unavailable")
        root = Path(__file__).resolve().parent.parent
        for key, path in (
                ("voice_assistant", str(root)),
                ("voice_assistant.core", str(root / "core")),
                ("voice_assistant.gui", str(root / "gui"))):
            if key not in sys.modules:
                pkg = types.ModuleType(key)
                pkg.__path__ = [path]
                sys.modules[key] = pkg
        from voice_assistant.gui.window_settings_think import (
            SettingsThinkMixin as ThinkSettingsMixin)

        class Label:
            def __init__(self):
                self.text = ""

            def setText(self, value):
                self.text = value

        class FakeInput:
            def __init__(self, t):
                self._t = t

            def text(self):
                return self._t

        attempt = "sha256:" + hashlib.sha256(
            b"k-try").hexdigest()
        lbl = Label()
        ThinkSettingsMixin._refresh_key_truth(
            lbl, "GEMINI_API_KEY", "Saved key",
            FakeInput("k-try"), attempt, lambda k: None)
        self.assertIn("didn't land", lbl.text)
        lbl = Label()
        ThinkSettingsMixin._refresh_key_truth(
            lbl, "GEMINI_API_KEY", "Saved key",
            FakeInput("k-try"), attempt, lambda k: "k-try")
        self.assertEqual(lbl.text, "Saved key: set")


if __name__ == "__main__":
    unittest.main()
