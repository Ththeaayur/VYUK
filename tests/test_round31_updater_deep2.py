import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.health import updater_check, updater_pending, updater_records
from core.health.updater_first_boot import _compile_inventory
from core.health.updater_policy import rollout_eligible
from core.health.updater_quiet_check import read_offer
from core.health.updater_transport import _transport_error


class RolloutGateShapes(unittest.TestCase):
    def test_opted_internal_never_grants_without_marker(self):
        manifest = {"version": "9.9.9", "rollout_pct": 0,
                    "cohorts": ["internal"]}
        got = rollout_eligible(manifest, "abc", ["internal"],
                               is_internal=False)
        self.assertFalse(got["eligible"])
        got = rollout_eligible(manifest, "abc", ["internal"],
                               is_internal="true")
        self.assertFalse(got["eligible"])

    def test_falsy_non_list_cohorts_are_malformed(self):
        for cohorts in (False, 0, ""):
            got = rollout_eligible(
                {"version": "9.9.9", "rollout_pct": 0,
                 "cohorts": cohorts}, "abc", [])
            self.assertTrue(got.get("malformed"), cohorts)

    def test_opted_string_is_not_a_cohort_list(self):
        got = rollout_eligible(
            {"version": "9.9.9", "rollout_pct": 0,
             "cohorts": ["early"]}, "abc", "early")
        self.assertFalse(got["eligible"])


class CheckShapes(unittest.TestCase):
    def test_non_string_feed_url_is_error_not_raise(self):
        for bad in (123, True, ["https://example.com/feed.json"]):
            got = updater_check.check(bad)
            self.assertEqual(got["state"], "error", bad)

    def test_oversized_manifest_is_error_not_untrusted(self):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size):
                return b"x" * size

        opener = mock.Mock()
        opener.open.return_value = Resp()
        with mock.patch.object(updater_check, "_opener_for",
                               return_value=opener), \
                mock.patch.object(updater_check, "_policy_refusal",
                                  return_value=None):
            got = updater_check.check(
                "https://example.com/updates.json")
        self.assertEqual(got["state"], "error")
        self.assertIn("256 KB", got["message"])


class BadVersionRecords(unittest.TestCase):
    def test_no_sha_mark_matches_any_feed_sha(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(updater_records, "_data_dir",
                                   return_value=Path(td)):
                updater_records.mark_version_bad("9.9.9", None)
                self.assertTrue(updater_records.is_version_bad(
                    "9.9.9", "a" * 64))
                self.assertTrue(updater_records.is_version_bad("9.9.9"))

    def test_notice_is_capped(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(updater_records, "_data_dir",
                                   return_value=Path(td)):
                updater_records.write_startup_notice("x" * 5000)
                self.assertLessEqual(
                    len(updater_records.read_startup_notice()), 2000)


class OfferAppliesShapes(unittest.TestCase):
    def test_false_like_applies_reads_false(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for value in ("false", "no", "0", 0, None):
                (root / "update_offer.json").write_text(json.dumps(
                    {"version": "9.9.9", "applies": value}))
                self.assertFalse(read_offer(root)["applies"], value)
            (root / "update_offer.json").write_text(json.dumps(
                {"version": "9.9.9", "applies": "yes"}))
            self.assertTrue(read_offer(root)["applies"])


class TransportShapes(unittest.TestCase):
    def test_hostless_credentialed_and_bad_port_urls_refuse(self):
        for url in ("https:///updates.json",
                    "https://user:pass@example.com/updates.json",
                    "https://example.com:99999/updates.json",
                    "https://exa mple.com/updates.json",
                    "https://example.com/update s.json"):
            self.assertIsNotNone(_transport_error(url), url)
        self.assertIsNone(_transport_error(
            "https://example.com/updates.json"))
        self.assertIsNone(_transport_error(
            "http://127.0.0.1:8765/updates.json"))


class FirstBootInventory(unittest.TestCase):
    def test_inventory_escape_is_fail_open_not_a_syntax_fail(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "tree"
            root.mkdir()
            (Path(td) / "evil.py").write_text("def broken(:\n")
            got = _compile_inventory(root, ["../evil.py"])
            self.assertIsNone(got["ok"])
            got = _compile_inventory(
                root, [str(Path(td) / "evil.py")])
            self.assertIsNone(got["ok"])

    def test_inventory_inside_tree_still_compiles(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "ok.py").write_text("VALUE = 1\n")
            (root / "bad.py").write_text("def broken(:\n")
            self.assertTrue(_compile_inventory(root, ["ok.py"])["ok"])
            self.assertFalse(_compile_inventory(root, ["bad.py"])["ok"])


class PendingShapes(unittest.TestCase):
    def test_marker_notes_and_stamp_are_sanitised(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tree = root / "staging" / "9.9.9"
            tree.mkdir(parents=True)
            marker = {"version": "9.9.9",
                      "files": {"core/version.py": "b" * 64},
                      "notes": {"forged": True},
                      "staged_at": 12345}
            with mock.patch.object(updater_pending, "_read_marker",
                                   return_value=marker), \
                    mock.patch.object(updater_pending, "_staging_dir",
                                      return_value=root / "staging"), \
                    mock.patch.object(updater_pending,
                                      "_frozen_windows",
                                      return_value=False):
                got = updater_pending.pending_update()
            self.assertEqual(got["notes"], "")
            self.assertIsNone(got["staged_at"])


if __name__ == "__main__":
    unittest.main()
