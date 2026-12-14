import unittest


class UiaVerifyAppearsTests(unittest.TestCase):
    def _snap(self, texts, tree_hash):
        return {"fg": "Notepad", "focus": "", "windows": ["Notepad"],
                "texts": texts, "tree_hash": tree_hash}

    def test_text_appears_met(self):
        from core.desktop.uia_verify import verify_expectation

        verdict, _reason = verify_expectation(
            "text Saved successfully appears",
            self._snap(["hello"], 1),
            self._snap(["hello", "Saved successfully"], 2))
        self.assertEqual(verdict, "met")

    def test_text_already_present_not_met(self):
        from core.desktop.uia_verify import verify_expectation

        verdict, _reason = verify_expectation(
            "text Saved successfully appears",
            self._snap(["Saved successfully"], 1),
            self._snap(["Saved successfully"], 1))
        self.assertEqual(verdict, "not-met")


class PerceptionStaleCheckTests(unittest.TestCase):
    def test_foreground_change_during_observe_refused(self):
        from core.desktop import perception_adapter as pa

        class Backend:
            def __init__(self):
                self.calls = 0

            def foreground_identity(self):
                self.calls += 1
                if self.calls == 1:
                    return {"hwnd": 1, "pid": 10, "title": "First"}
                return {"hwnd": 2, "pid": 20, "title": "Second"}

            def bounds(self):
                return (0, 0, 800, 600)

            def capture(self):
                return b"frame"

            def ocr_words(self, capture):
                return []

            def marks(self, capture, ocr_words):
                return []

            def controls(self):
                return []

            def pixels(self, capture):
                return {}

        snap = pa.observe(backend=Backend())
        self.assertEqual(snap["capture_status"], "failed")
        self.assertIn("foreground changed", snap["capture_reason"])

    def test_stable_foreground_ok(self):
        from core.desktop import perception_adapter as pa

        class Backend:
            def foreground_identity(self):
                return {"hwnd": 1, "pid": 10, "title": "First"}

            def bounds(self):
                return (0, 0, 800, 600)

            def capture(self):
                return b"frame"

            def ocr_words(self, capture):
                return []

            def marks(self, capture, ocr_words):
                return []

            def controls(self):
                return []

            def pixels(self, capture):
                return {}

        snap = pa.observe(backend=Backend())
        self.assertEqual(snap["capture_status"], "ok")


class ControlBaseFailsafeTests(unittest.TestCase):
    def test_logger_and_warned_flag_exist(self):
        from core.desktop import control_base

        self.assertTrue(hasattr(control_base, "_logger"))
        self.assertTrue(hasattr(control_base, "_failsafe_consult_warned"))


class BrowserSessionPathTests(unittest.TestCase):
    def test_path_imported(self):
        from core.desktop import browser_session
        from pathlib import Path

        self.assertIs(browser_session.Path, Path)


if __name__ == "__main__":
    unittest.main()
