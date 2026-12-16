from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import skill_signing
from core.health import updater_check, updater_policy, updater_quiet_check
from core.health import updater_records, updater_stage
from core.health import updater_verify as uv
from core.version import canonical_version, parse_version, version_newer

SHA = "a" * 64
BASE = {"version": "1.1.0", "url": "https://x.example/u.zip",
        "sha256": SHA}


class VersionEdges(unittest.TestCase):
    def test_parse_never_raises(self):
        for text in ["\u00b2.0.0", "\u0661.0.0", "\uff11.0.0",
                     "1..0", "1.0.x", "v1.0", "1.0.0-beta", "",
                     None, 12, "1.2.3.4.5.6.7.8.9", "1234567890.0"]:
            self.assertIsNone(parse_version(text), text)

    def test_comparison_edges(self):
        self.assertTrue(version_newer("1.0.0.1", "1.0.0"))
        self.assertTrue(version_newer("2.0", "1.0.0"))
        self.assertTrue(version_newer("1.10.0", "1.9.0"))
        self.assertFalse(version_newer("1.0", "1.0.0"))
        self.assertFalse(version_newer("1.0.0", "1.0.0.0"))
        self.assertFalse(version_newer("0.9.9", "1.0.0"))
        self.assertFalse(version_newer("garbage", "1.0.0"))

    def test_canonical_identity(self):
        self.assertEqual(canonical_version("01.1.0"), "1.1.0")
        self.assertEqual(canonical_version(" 1.1 "), "1.1.0")
        self.assertEqual(canonical_version("1.1.0.0"), "1.1.0")
        self.assertEqual(canonical_version("1.0.0.1"), "1.0.0.1")
        self.assertIsNone(canonical_version("1.x"))


class RolloutPolicy(unittest.TestCase):
    def test_deterministic_and_monotonic(self):
        ids = [f"install-{i}" for i in range(200)]
        for pct in (0, 1, 25, 50, 99, 100):
            manifest = {"version": "2.0.0", "rollout_pct": pct}
            first = [updater_policy.rollout_eligible(manifest, i)
                     ["eligible"] for i in ids]
            again = [updater_policy.rollout_eligible(manifest, i)
                     ["eligible"] for i in ids]
            self.assertEqual(first, again)
            if pct == 0:
                self.assertFalse(any(first))
            if pct == 100:
                self.assertTrue(all(first))
            if pct == 50:
                self.assertTrue(70 <= sum(first) <= 130, sum(first))
        low = {"version": "2.0.0", "rollout_pct": 25}
        high = {"version": "2.0.0", "rollout_pct": 75}
        for i in ids:
            if updater_policy.rollout_eligible(low, i)["eligible"]:
                self.assertTrue(
                    updater_policy.rollout_eligible(high, i)["eligible"])

    def test_malformed_fields_are_errors_not_guesses(self):
        for manifest in (
                {"version": "2.0.0", "revoked_versions": "2.0.0"},
                {"version": "2.0.0", "revoked_versions": {"2.0.0": 1}},
                {"version": "2.0.0", "revoked_versions": [2]},
                {"version": "2.0.0", "revoked": "true"},
                {"version": "2.0.0", "rollout_pct": 50.0},
                {"version": "2.0.0", "rollout_pct": True},
                {"version": "2.0.0", "rollout_pct": 101},
                {"version": "2.0.0", "cohorts": "early"},
                {"version": "2.0.0", "cohorts": [123]}):
            got = updater_policy.rollout_eligible(manifest, "abc")
            self.assertTrue(got.get("malformed"), manifest)
            self.assertFalse(got["eligible"])

    def test_revoked_canonical_and_beats_cohorts(self):
        manifest = {"version": "02.0.0", "rollout_pct": 0,
                    "cohorts": ["early", "internal"],
                    "revoked_versions": ["2.0"]}
        got = updater_policy.rollout_eligible(
            manifest, "abc", opted_in=["early"], is_internal=True)
        self.assertTrue(got["revoked"])
        self.assertFalse(got["eligible"])

    def test_cohort_beats_zero_pct(self):
        manifest = {"version": "2.0.0", "rollout_pct": 0,
                    "cohorts": ["early"]}
        got = updater_policy.rollout_eligible(
            manifest, "abc", opted_in=["early"])
        self.assertTrue(got["eligible"])
        self.assertEqual(got["cohort"], "early")


class CheckSimulation(unittest.TestCase):
    def setUp(self):
        self.seed = os.urandom(32)
        self.pub = skill_signing.public_key_from_seed(self.seed)

    def run_check(self, manifest=None, raw=None, marker=None):
        raw = raw if raw is not None else json.dumps(manifest).encode()
        files = {
            "https://feed.example/updates.json": raw,
            "https://feed.example/updates.json.sig": base64.b64encode(
                skill_signing.sign_message(self.seed, raw)),
        }

        class Resp:
            def __init__(self, body):
                self.body = body

            def read(self, n=-1):
                return self.body[:n]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class Opener:
            def open(self, req, timeout=None):
                if req.full_url in files:
                    return Resp(files[req.full_url])
                raise urllib.error.HTTPError(
                    req.full_url, 404, "not found", None, None)

        discard = mock.MagicMock(return_value={"state": "discarded"})
        with mock.patch.object(uv, "PINNED_UPDATE_PUBLIC_KEY", self.pub), \
                mock.patch.object(updater_check, "_opener_for",
                                  lambda url: Opener()), \
                mock.patch("core.health.updater_verify._opener_for",
                           lambda url: Opener()), \
                mock.patch("core.health.updater_pending._read_marker",
                           return_value=marker), \
                mock.patch(
                    "core.health.updater_rollback.discard_staged_update",
                    discard):
            result = updater_check.check(
                "https://feed.example/updates.json")
        result["_discard"] = discard.called
        return result

    def test_available_canonical(self):
        got = self.run_check({**BASE, "version": "01.1.0"})
        self.assertEqual(got["state"], "available")
        self.assertEqual(got["version"], "1.1.0")

    def test_downgrade_is_up_to_date(self):
        got = self.run_check({**BASE, "version": "0.9.0"})
        self.assertEqual(got["state"], "up_to_date")
        self.assertFalse(got["_discard"])

    def test_revoked_older_version_is_history(self):
        got = self.run_check(
            {**BASE, "version": "0.9.0", "revoked": True},
            marker={"version": "1.1.0"})
        self.assertEqual(got["state"], "up_to_date")
        self.assertFalse(got["_discard"])

    def test_revoked_newer_discards_only_matching_staged(self):
        manifest = {**BASE, "revoked_versions": ["1.1.0"]}
        got = self.run_check(manifest, marker={"version": "1.2.0"})
        self.assertEqual(got["state"], "revoked")
        self.assertFalse(got["_discard"])
        got = self.run_check(manifest, marker={"version": "01.1.0"})
        self.assertEqual(got["state"], "revoked")
        self.assertTrue(got["_discard"])

    def test_revoked_running_version(self):
        got = self.run_check({**BASE, "version": "1.0.0",
                              "revoked": True})
        self.assertEqual(got["state"], "revoked")

    def test_bad_zip_transport_not_offered(self):
        for url in ("http://x.example/u.zip", "file:///etc/passwd",
                    "ftp://x.example/u.zip"):
            got = self.run_check({**BASE, "url": url})
            self.assertEqual(got["state"], "error", url)

    def test_min_version_above_remote_is_broken_feed(self):
        got = self.run_check({**BASE, "min_version": "1.2.0"})
        self.assertEqual(got["state"], "error")

    def test_notes_shape_and_cap(self):
        got = self.run_check({**BASE, "notes": {"x": 1}})
        self.assertEqual(got["notes"], "")
        got = self.run_check({**BASE, "notes": "n" * 9000})
        self.assertEqual(len(got["notes"]), 4000)

    def test_malformed_signed_feed(self):
        self.assertEqual(self.run_check(raw=b"{not json")["state"],
                         "error")
        self.assertEqual(self.run_check(raw=b"[1,2]")["state"],
                         "error")
        got = self.run_check({**BASE, "version": "\u00b2.0.0"})
        self.assertEqual(got["state"], "error")

    def test_tampered_manifest_untrusted(self):
        raw = json.dumps(BASE).encode()
        tampered = raw.replace(b"1.1.0", b"9.9.9")
        files = {
            "https://feed.example/updates.json": tampered,
            "https://feed.example/updates.json.sig": base64.b64encode(
                skill_signing.sign_message(self.seed, raw)),
        }

        class Resp:
            def __init__(self, body):
                self.body = body

            def read(self, n=-1):
                return self.body[:n]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class Opener:
            def open(self, req, timeout=None):
                if req.full_url in files:
                    return Resp(files[req.full_url])
                raise urllib.error.HTTPError(
                    req.full_url, 404, "not found", None, None)

        with mock.patch.object(uv, "PINNED_UPDATE_PUBLIC_KEY", self.pub), \
                mock.patch.object(updater_check, "_opener_for",
                                  lambda url: Opener()), \
                mock.patch("core.health.updater_verify._opener_for",
                           lambda url: Opener()):
            got = updater_check.check(
                "https://feed.example/updates.json")
        self.assertEqual(got["state"], "untrusted")
        self.assertNotIn("version", got)

    def test_feed_404_is_error(self):
        class Opener:
            def open(self, req, timeout=None):
                raise urllib.error.HTTPError(
                    req.full_url, 404, "not found", None, None)

        with mock.patch.object(updater_check, "_opener_for",
                               lambda url: Opener()):
            got = updater_check.check(
                "https://feed.example/updates.json")
        self.assertEqual(got["state"], "error")
        self.assertIn("404", got["message"])


class BadVersionIdentity(unittest.TestCase):
    def test_respelled_version_stays_bad(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with mock.patch.object(updater_records, "_data_dir",
                                   return_value=root):
                updater_records.mark_version_bad("1.1.0", SHA)
                self.assertTrue(
                    updater_records.is_version_bad("01.1.0", SHA))
                self.assertTrue(
                    updater_records.is_version_bad("1.1", SHA))
                self.assertFalse(
                    updater_records.is_version_bad("1.1.0", "b" * 64))
                self.assertTrue(
                    updater_records.clear_bad_version("01.1"))
                self.assertFalse(
                    updater_records.is_version_bad("1.1.0", SHA))


class DownloadResume(unittest.TestCase):
    def _opener(self, responses):
        queue = list(responses)

        class Opener:
            def open(self, req, timeout=None):
                return queue.pop(0)

        return Opener()

    def _resp(self, status, headers, body):
        class Resp:
            def __init__(self):
                self.status = status
                self.headers = headers
                self._body = body
                self._done = False

            def read(self, n=-1):
                if self._done:
                    return b""
                self._done = True
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        return Resp()

    def test_wrong_content_range_restarts_fresh(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "u.zip"
            dest.with_suffix(".zip.part").write_bytes(b"A" * 100)
            responses = [
                self._resp(206, {"Content-Length": "100",
                                 "Content-Range": "bytes 0-99/200"},
                           b"B" * 100),
                self._resp(200, {"Content-Length": "200"},
                           b"C" * 200),
            ]
            opener = self._opener(responses)
            with mock.patch.object(updater_stage, "_opener_for",
                                   lambda url: opener):
                got = updater_stage._download_resumable(
                    "https://x.example/u.zip", dest)
            self.assertIsNone(got)
            self.assertEqual(dest.read_bytes(), b"C" * 200)

    def test_correct_resume_appends(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "u.zip"
            dest.with_suffix(".zip.part").write_bytes(b"A" * 100)
            responses = [self._resp(
                206, {"Content-Length": "100",
                      "Content-Range": "bytes 100-199/200"}, b"B" * 100)]
            opener = self._opener(responses)
            with mock.patch.object(updater_stage, "_opener_for",
                                   lambda url: opener):
                got = updater_stage._download_resumable(
                    "https://x.example/u.zip", dest)
            self.assertIsNone(got)
            self.assertEqual(dest.read_bytes(),
                             b"A" * 100 + b"B" * 100)

    def test_oversize_content_length_refused(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "u.zip"
            huge = str(updater_stage._MAX_DOWNLOAD_BYTES + 1)
            responses = [self._resp(200, {"Content-Length": huge}, b"")]
            opener = self._opener(responses)
            with mock.patch.object(updater_stage, "_opener_for",
                                   lambda url: opener):
                got = updater_stage._download_resumable(
                    "https://x.example/u.zip", dest)
            self.assertIn("refused", got)
            self.assertFalse(dest.exists())

    def test_streaming_past_cap_refused(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "u.zip"
            responses = [self._resp(200, {}, b"x" * 2048)]
            with mock.patch.object(updater_stage, "_opener_for",
                                   lambda url: self._opener(responses)), \
                    mock.patch.object(updater_stage,
                                      "_MAX_DOWNLOAD_BYTES", 1024):
                got = updater_stage._download_resumable(
                    "https://x.example/u.zip", dest)
            self.assertIn("refused", got)
            self.assertFalse(dest.exists())
            self.assertFalse(dest.with_suffix(".zip.part").exists())

    def test_negative_content_length_is_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "u.zip"
            responses = [self._resp(200, {"Content-Length": "-5"},
                                    b"hello")]
            opener = self._opener(responses)
            with mock.patch.object(updater_stage, "_opener_for",
                                   lambda url: opener):
                got = updater_stage._download_resumable(
                    "https://x.example/u.zip", dest)
            self.assertIsNone(got)
            self.assertEqual(dest.read_bytes(), b"hello")


class QuietCadence(unittest.TestCase):
    def test_error_and_untrusted_keep_offer_and_retry_hourly(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)
            avail = {"state": "available", "version": "1.1.0",
                     "notes": "n", "applies": True}
            updater_quiet_check.maybe_quiet_check(
                now=now, data_dir=root, check_fn=lambda: avail,
                voice_active_fn=lambda: False)
            self.assertEqual(
                updater_quiet_check.read_offer(root)["version"],
                "1.1.0")
            later = now + timedelta(hours=25)
            updater_quiet_check.maybe_quiet_check(
                now=later, data_dir=root,
                check_fn=lambda: {"state": "error",
                                  "message": "offline"},
                voice_active_fn=lambda: False)
            self.assertIsNotNone(updater_quiet_check.read_offer(root))
            due, _ = updater_quiet_check.quiet_check_due(
                later + timedelta(hours=2), root)
            self.assertTrue(due)
            updater_quiet_check.maybe_quiet_check(
                now=later + timedelta(hours=2), data_dir=root,
                check_fn=lambda: {"state": "untrusted",
                                  "message": "sig"},
                voice_active_fn=lambda: False)
            self.assertIsNotNone(updater_quiet_check.read_offer(root))
            due, _ = updater_quiet_check.quiet_check_due(
                later + timedelta(hours=4), root)
            self.assertTrue(due)
            due, _ = updater_quiet_check.quiet_check_due(
                later + timedelta(hours=2, minutes=30), root)
            self.assertFalse(due)

    def test_up_to_date_clears_offer(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)
            avail = {"state": "available", "version": "1.1.0",
                     "notes": "n", "applies": True}
            updater_quiet_check.maybe_quiet_check(
                now=now, data_dir=root, check_fn=lambda: avail,
                voice_active_fn=lambda: False)
            updater_quiet_check.maybe_quiet_check(
                now=now + timedelta(hours=25), data_dir=root,
                check_fn=lambda: {"state": "up_to_date",
                                  "version": "1.0.0"},
                voice_active_fn=lambda: False)
            self.assertIsNone(updater_quiet_check.read_offer(root))


if __name__ == "__main__":
    unittest.main()
