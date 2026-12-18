import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import settings_portability as sp
from core import settings_search as ss
from core.settings_schema import SettingsStore, build_rows


class _FakeStore:
    def __init__(self, data=None):
        self.d = dict(data or {})

    def allKeys(self):
        return list(self.d)

    def value(self, key, default=None):
        return self.d.get(key, default)

    def setValue(self, key, value):
        self.d[key] = value

    def remove(self, key):
        self.d.pop(key, None)

    def sync(self):
        pass


_TITLES = list(ss.CARD_SYNONYMS)


class SearchHonestyTests(unittest.TestCase):
    def test_curly_apostrophe_query_finds_card(self):
        self.assertIn(
            "What's new", ss.rank_cards("what\u2019s new", _TITLES))

    def test_missing_apostrophe_query_finds_card(self):
        self.assertIn(
            "Microphone", ss.rank_cards("cant hear me", _TITLES))

    def test_accented_query_folds(self):
        self.assertEqual(ss.fold_search_text("caf\u00e9"), "cafe")

    def test_previously_unregistered_cards_searchable(self):
        for query, title in (
                ("permissions", "Permissions"),
                ("smart home", "Home hub"),
                ("byok", "Your own model keys"),
                ("spending", "Usage & cost"),
                ("backup password", "Backup passphrase"),
                ("crash reports", "Feedback & crash reports"),
                ("paired phone", "Devices"),
                ("get help", "Help")):
            self.assertIn(title, ss.rank_cards(query, _TITLES), query)

    def test_secret_cards_voice_line_says_typing(self):
        for title in ("Backup passphrase", "Home hub",
                      "Your own model keys"):
            self.assertEqual(ss.card_class(title), "C", title)
            self.assertIn("typing", ss.card_voice_line(title))

    def test_permissions_voice_cannot_flip(self):
        self.assertEqual(ss.card_class("Permissions"), "A")
        self.assertIn("can't flip", ss.card_voice_line("Permissions"))

    def test_body_hay_folds_too(self):
        tier = ss.match_tier(
            "what\u2019s new", "Doctor",
            hay="see what's new in this build")
        self.assertEqual(tier, ss.TIER_BODY)


class ImportConflictTests(unittest.TestCase):
    def test_clamped_values_named(self):
        planned, skipped = sp.plan_import(
            {"appearance/font_scale": 99, "sounds_volume": -5})
        self.assertEqual(planned["appearance/font_scale"], 3.0)
        self.assertEqual(
            sorted(skipped["clamped"]),
            ["appearance/font_scale", "sounds_volume"])

    def test_in_range_values_not_clamped(self):
        _planned, skipped = sp.plan_import(
            {"appearance/font_scale": 1.5})
        self.assertEqual(skipped["clamped"], [])

    def test_changed_vs_unchanged(self):
        store = _FakeStore({"theme": "Sunset", "sounds_volume": 0.5})
        planned, _skipped = sp.plan_import(
            {"theme": "Sunset", "sounds_volume": 0.9})
        changed, unchanged = sp.import_changes(store, planned)
        self.assertEqual(changed, ["sounds_volume"])
        self.assertEqual(unchanged, ["theme"])

    def test_absent_key_matching_default_is_unchanged(self):
        store = _FakeStore()
        planned, _skipped = sp.plan_import({"theme": "Cyan"})
        changed, unchanged = sp.import_changes(store, planned)
        self.assertEqual(changed, [])
        self.assertEqual(unchanged, ["theme"])

    def test_bool_never_equals_int(self):
        store = _FakeStore({"sounds_enabled": 1})
        changed, unchanged = sp.import_changes(
            store, {"sounds_enabled": True})
        self.assertEqual(changed, ["sounds_enabled"])
        self.assertEqual(unchanged, [])


class StoreRowHonestyTests(unittest.TestCase):
    def test_config_backed_rows_not_presented_as_current(self):
        rows = {row.name: row
                for row in build_rows(SettingsStore(_FakeStore()))}
        for name in ("live_voice", "local_voice", "language",
                     "tts_loudness_enabled", "voice_auto_switch"):
            self.assertFalse(rows[name].value_known, name)
            self.assertFalse(rows[name].modified, name)
            self.assertTrue(rows[name].owner, name)

    def test_qsettings_rows_known_and_modified_tracked(self):
        store = _FakeStore({"theme": "Sunset"})
        rows = {row.name: row
                for row in build_rows(SettingsStore(store))}
        self.assertTrue(rows["theme"].value_known)
        self.assertTrue(rows["theme"].modified)
        self.assertFalse(rows["orb_style"].modified)


class ResetScopeTextTests(unittest.TestCase):
    def test_doctor_reset_names_full_scope(self):
        source = (Path(__file__).resolve().parents[1]
                  / "gui" / "window_pages_system.py").read_text(
                      encoding="utf-8")
        for phrase in ("consent choices", "drafts", "device picks",
                       "this session keeps running as it "):
            self.assertIn(phrase, source)

    def test_import_note_names_changed_and_clamped(self):
        source = (Path(__file__).resolve().parents[1]
                  / "gui" / "window_shell_settingsio.py").read_text(
                      encoding="utf-8")
        self.assertIn("already matched", source)
        self.assertIn("nearest ", source)
        self.assertIn("Nothing changed", source)


if __name__ == "__main__":
    unittest.main()
