"""Updates Phase 5 — what's-new display (U-10).

Changelog ENTRIES to 6.3.0 (record-backed, never fabricated)
plus the Home what's-new line: first launch on a new version
shows the newest pending entry once; tapping it opens
Settings → Advanced "What's new" and marks seen, "dismiss"
marks seen without opening it. The full Home window may not
build in this cell (sounddevice) — the tests run the real
mixin methods headless, as the Phase 2 tests did.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
import types as _types_mod
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from PySide6.QtWidgets import QApplication as _QA  # noqa: E402
    from PySide6.QtWidgets import QLabel as _QLabel  # noqa: E402
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    _QT = False

_APP = None
_VA_SNAPSHOT = {}
HomeHudMixin = None


def setUpModule():
    """Synthesise the voice_assistant.* alias (the
    test_updates_phase1_gui shape) and import the Home HUD
    mixin under Qt, so the real refresh/tap methods run
    headless."""
    global _APP, _VA_SNAPSHOT, HomeHudMixin
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    gui = _types_mod.ModuleType("voice_assistant.gui")
    gui.__path__ = [os.path.join(tree, "gui")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    sys.modules["voice_assistant.gui"] = gui
    if not _QT:
        return
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    try:
        from gui.window_home_hud import HomeHudMixin as _HHM  # noqa: E402
        HomeHudMixin = _HHM
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        HomeHudMixin = None


def tearDownModule():
    """Restore the voice_assistant.* modules."""
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        if key not in _VA_SNAPSHOT:
            del sys.modules[key]
    for key, mod in _VA_SNAPSHOT.items():
        sys.modules[key] = mod


# ---------------------------------------------------------------------------
# Changelog data to 1.0.0 (renamed from 6.3.0 in the v1 rename, 2026-12-07)
# ---------------------------------------------------------------------------

class ChangelogEntriesTests(unittest.TestCase):
    def test_entries_reach_1_0_0(self):
        from core.changelog import ENTRIES, LATEST_VERSION

        versions = [v for v, _ in ENTRIES]
        self.assertEqual(LATEST_VERSION, "1.0.0")
        self.assertIn("6.1.0", versions)
        self.assertIn("6.2.0", versions)
        self.assertIn("1.0.0", versions)

    def test_6_0_0_omitted_not_fabricated(self):
        """6.0.0 shipped (per the v6.1.0 record) but no record
        of what it contained survives — it is omitted, and the
        docstring says so, rather than invented."""
        from core.changelog import ENTRIES

        versions = [v for v, _ in ENTRIES]
        self.assertNotIn("6.0.0", versions)
        from core import changelog as _cl

        self.assertIn("6.0.0", _cl.__doc__)
        self.assertIn("OMITTED", _cl.__doc__)

    def test_pending_from_6_2_0_is_only_1_0_0(self):
        from core.changelog import pending_entries

        entries = pending_entries("6.2.0")
        self.assertEqual([e["version"] for e in entries], ["1.0.0"])

    def test_pending_from_6_0_0_skips_the_omission(self):
        from core.changelog import pending_entries

        entries = pending_entries("6.0.0")
        self.assertEqual([e["version"] for e in entries],
                         ["6.1.0", "6.2.0", "1.0.0"])

    def test_pending_from_1_0_0_is_empty(self):
        """v1 rename regression (run #25 banner): a 1.0.0
        install owes nothing — the old 5.x/6.x entries are
        numerically greater than 1.0.0, so a numeric "newer"
        check wrongly shows "New in VYUK 6.2.0". Ship order
        says 1.0.0 is the latest entry, so nothing is pending."""
        from core.changelog import pending_entries

        self.assertEqual(pending_entries("1.0.0"), [])

    def test_1_0_0_headline_is_record_backed(self):
        from core.changelog import ENTRIES

        text = dict(ENTRIES)["1.0.0"]
        for phrase in ("Gaps arc", "retention", "click anywhere",
                       "WhatsApp", "full debug pass"):
            self.assertIn(phrase, text)
        self.assertNotIn("755 tools", text)


# ---------------------------------------------------------------------------
# Home line — pure function (gui/room_home, no Qt)
# ---------------------------------------------------------------------------

class WhatsNewLineTests(unittest.TestCase):
    ENTRIES = [{"version": "6.2.0", "text": "Mic asks first."},
               {"version": "6.3.0", "text": "Click anywhere."}]

    def test_whats_new_shows_newest_headline(self):
        from gui.room_home import update_line_for

        shown = update_line_for(None, None,
                                whats_new=self.ENTRIES)
        self.assertTrue(shown["visible"])
        self.assertEqual(shown["text"],
                         "New in VYUK 6.3.0: Click anywhere.")
        self.assertEqual(shown["action"], "whats_new")

    def test_staged_beats_whats_new(self):
        from gui.room_home import update_line_for

        shown = update_line_for(
            None, {"version": "6.3.0"}, whats_new=self.ENTRIES)
        self.assertIn("restart VYUK to install it", shown["text"])
        self.assertEqual(shown["action"], "settings_about")

    def test_offer_beats_whats_new(self):
        """A newer version waiting is more actionable than news
        about the one just installed; the pending entries
        survive unmarked and surface once the offer clears."""
        from gui.room_home import update_line_for

        shown = update_line_for(
            {"version": "6.4.0", "applies": True}, None,
            whats_new=self.ENTRIES)
        self.assertEqual(shown["action"], "settings_about")
        self.assertIn("VYUK 6.4.0 is ready", shown["text"])

    def test_no_whats_new_falls_back_to_offer(self):
        from gui.room_home import update_line_for

        shown = update_line_for(
            {"version": "6.4.0", "applies": True}, None,
            whats_new=[])
        self.assertEqual(shown["action"], "settings_about")

    def test_malformed_entries_are_skipped(self):
        from gui.room_home import update_line_for

        shown = update_line_for(
            None, None,
            whats_new=[{"version": "", "text": ""},
                       {"version": "6.3.0", "text": ""}])
        self.assertFalse(shown["visible"])
        self.assertIsNone(shown["text"])


# ---------------------------------------------------------------------------
# GUI: Home refresh + tap (Qt, real mixin methods)
# ---------------------------------------------------------------------------

@unittest.skipUnless(_QT, "Qt unavailable")
class HomeHudWhatsNewTests(unittest.TestCase):
    def _mixin(self):
        if HomeHudMixin is None:
            raise unittest.SkipTest(
                "HomeHudMixin unavailable (no Qt/GUI import)")
        mixin = HomeHudMixin()
        mixin.home_update_line = _QLabel("")
        mixin.visualizer = None
        mixin.settings = None
        return mixin

    def _patch_qsettings(self, store):
        """A dict-backed QSettings stand-in, so dismiss really
        persists and the next refresh really hides the line."""
        from core import config_spec as _cs

        def _get(key, settings=None):
            return store.get(key)

        def _set_noted(key, value, settings=None):
            store[key] = value
            return True

        return (mock.patch.object(_cs, "qsettings_get", _get),
                mock.patch.object(_cs, "qsettings_set_noted",
                                  _set_noted))

    def test_refresh_shows_whats_new_line(self):
        mixin = self._mixin()
        store = {"onboarded": True,
                 "changelog/last_seen_version": "6.2.0"}
        get_p, set_p = self._patch_qsettings(store)
        with get_p, set_p:
            HomeHudMixin._refresh_home_update_line(mixin)
        self.assertTrue(mixin.home_update_line.isVisible())
        self.assertIn("New in VYUK 1.0.0:",
                      mixin.home_update_line.text())
        self.assertIn('href="whatsnew"',
                      mixin.home_update_line.text())
        self.assertIn('href="dismiss"',
                      mixin.home_update_line.text())

    def test_refresh_hides_when_up_to_date(self):
        mixin = self._mixin()
        mixin.home_update_line.setVisible(True)
        store = {"onboarded": True,
                 "changelog/last_seen_version": "1.0.0"}
        get_p, set_p = self._patch_qsettings(store)
        with get_p, set_p:
            HomeHudMixin._refresh_home_update_line(mixin)
        self.assertFalse(mixin.home_update_line.isVisible())

    def test_refresh_hides_for_fresh_install(self):
        """Onboarding baselines the key; a fresh install with
        no record yet shows no backlog line either."""
        mixin = self._mixin()
        store = {"onboarded": False,
                 "changelog/last_seen_version": None}
        get_p, set_p = self._patch_qsettings(store)
        with get_p, set_p:
            HomeHudMixin._refresh_home_update_line(mixin)
        self.assertFalse(mixin.home_update_line.isVisible())

    def test_dismiss_marks_seen_and_hides_line(self):
        mixin = self._mixin()
        store = {"onboarded": True,
                 "changelog/last_seen_version": "6.2.0"}
        get_p, set_p = self._patch_qsettings(store)
        with get_p, set_p:
            HomeHudMixin._refresh_home_update_line(mixin)
            self.assertTrue(mixin.home_update_line.isVisible())
            HomeHudMixin._on_home_update_line_activated(mixin,
                                                        "dismiss")
        self.assertEqual(store["changelog/last_seen_version"],
                         "1.0.0")
        self.assertFalse(mixin.home_update_line.isVisible())

    def test_tapping_whats_new_opens_card_and_marks_seen(self):
        mixin = self._mixin()
        store = {"onboarded": True,
                 "changelog/last_seen_version": "6.2.0"}
        opened = []
        mixin.show_settings_card = lambda title: opened.append(title)
        get_p, set_p = self._patch_qsettings(store)
        with get_p, set_p:
            HomeHudMixin._on_home_update_line_activated(
                mixin, "whatsnew")
        self.assertEqual(opened, ["What's new"])
        self.assertEqual(store["changelog/last_seen_version"],
                         "1.0.0")


if __name__ == "__main__":
    unittest.main()
