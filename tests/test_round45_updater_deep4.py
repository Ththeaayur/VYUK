import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core.health import (updater_apply, updater_check, updater_manifest,
                         updater_pending, updater_policy,
                         updater_quiet_check, updater_stage,
                         updater_transport, updater_verify)
from core.health.updater_policy import rollout_eligible


class _Resp:
    def __init__(self, body=b"", status=200, headers=None):
        self._body = io.BytesIO(body)
        self.status = status
        self.headers = headers or {}

    def read(self, n=-1):
        return self._body.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Opener:
    def __init__(self, resp):
        self.resp = resp
        self.urls = []

    def open(self, request, timeout=None):
        self.urls.append(request.full_url)
        return self.resp


def _check_raw(raw):
    opener = _Opener(_Resp(raw))
    with mock.patch.object(updater_check, "_policy_refusal",
                           return_value=None), \
            mock.patch.object(updater_check, "_opener_for",
                              return_value=opener), \
            mock.patch.object(updater_check,
                              "_verify_feed_signature",
                              return_value=None), \
            mock.patch.object(updater_policy, "install_id",
                              return_value="abc123"), \
            mock.patch.object(updater_policy, "opted_in_cohorts",
                              return_value=[]), \
            mock.patch.object(updater_policy,
                              "is_internal_install",
                              return_value=False):
        return updater_check.check("https://example.com/feed.json")


class RunningRevocationAndDuplicateKeys(unittest.TestCase):
    def test_running_version_revoked_by_older_feed(self):
        raw = json.dumps({
            "version": "0.9.0", "rollout_pct": 100,
            "revoked_versions": ["1.0.0"]}).encode()
        got = _check_raw(raw)
        self.assertEqual(got["state"], "revoked", got)
        self.assertEqual(got["version"], "1.0.0", got)

    def test_duplicate_manifest_keys_refused(self):
        raw = (b'{"version": "0.9.0", "version": "2.0.0",'
               b' "rollout_pct": 100}')
        got = _check_raw(raw)
        self.assertEqual(got["state"], "error", got)
        self.assertIn("duplicate", got["message"].lower(), got)


class RolloutCohortIdentity(unittest.TestCase):
    def test_unknown_and_general_cohorts_do_not_bypass_pct(self):
        for cohorts, opted in ((["beta"], ["beta"]),
                               (["general"], ["general"])):
            got = rollout_eligible(
                {"version": "2.0.0", "rollout_pct": 0,
                 "cohorts": cohorts}, "abc", opted)
            self.assertFalse(got["eligible"], got)

    def test_empty_install_id_no_pct_reroll(self):
        got = rollout_eligible(
            {"version": "2.0.0", "rollout_pct": 50}, "", [])
        self.assertFalse(got["eligible"], got)
        got = rollout_eligible(
            {"version": "2.0.0", "rollout_pct": 100}, "", [])
        self.assertTrue(got["eligible"], got)

    def test_unpersistable_install_id_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "file"
            blocker.write_text("x", encoding="utf-8")
            self.assertEqual(
                updater_policy.install_id(blocker / "data"), "")

    def test_cohort_file_case_dedupe_and_setter_normalises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "update_cohorts.json").write_text(
                json.dumps({"cohorts": [" Early ", "EARLY",
                                        "general", "beta"]}),
                encoding="utf-8")
            self.assertEqual(
                updater_policy.opted_in_cohorts(root), ["early"])
            got = updater_policy.set_cohort_opt_in(
                " Early ", True, root)
            self.assertTrue(got["ok"], got)
            self.assertEqual(got["cohorts"], ["early"])
            got = updater_policy.set_cohort_opt_in(
                "general", True, root)
            self.assertFalse(got["ok"], got)


class DownloadResumeIdentity(unittest.TestCase):
    def _download(self, root, resp, part_bytes=None):
        dest = root / "u.zip"
        if part_bytes is not None:
            (root / "u.zip.part").write_bytes(part_bytes)
        opener = _Opener(resp)
        with mock.patch.object(updater_stage, "_opener_for",
                               return_value=opener):
            return updater_stage._download_resumable(
                "https://example.com/u.zip", dest,
                version="2.0.0"), dest

    def test_non_200_206_status_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            got, dest = self._download(
                Path(tmp), _Resp(b"", 204,
                                 {"Content-Length": "0"}))
            self.assertIsNotNone(got)
            self.assertFalse(dest.exists())

    def test_206_range_total_mismatch_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            resp = _Resp(b"def", 206, {
                "Content-Length": "3",
                "Content-Range": "bytes 3-5/999"})
            got, dest = self._download(root, resp, b"abc")
            self.assertIsNotNone(got)
            self.assertFalse(dest.exists())
            self.assertEqual(
                (root / "u.zip.part").read_bytes(), b"abcdef")

    def test_part_symlink_never_written_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "victim.txt"
            target.write_text("keep", encoding="utf-8")
            os.symlink(target, root / "u.zip.part")
            resp = _Resp(b"zipbytes", 200,
                         {"Content-Length": "8"})
            got, dest = self._download(root, resp)
            self.assertIsNone(got)
            self.assertEqual(target.read_text(encoding="utf-8"),
                             "keep")
            self.assertEqual(dest.read_bytes(), b"zipbytes")


class ExtractBoundsDuplicates(unittest.TestCase):
    def _extract(self, root, entries, cap=None):
        zpath = root / "u.zip"
        with zipfile.ZipFile(zpath, "w",
                             zipfile.ZIP_DEFLATED) as arc:
            for name, data in entries:
                arc.writestr(name, data)
        patches = [mock.patch.object(
            updater_stage, "_staging_dir",
            lambda: root / "staging")]
        if cap is not None:
            patches.append(mock.patch.object(
                updater_stage, "_MAX_EXTRACTED_BYTES", cap))
        for p in patches:
            p.start()
        try:
            return updater_stage._extract_staged(zpath, "2.0.0")
        finally:
            for p in patches:
                p.stop()

    def test_duplicate_and_case_duplicate_entries_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            got = self._extract(root, [
                ("core/version.py", 'VERSION="2.0.0"\n'),
                ("core/version.py", 'VERSION="9.9.9"\n')])
            self.assertIn("error", got)
            got = self._extract(root, [
                ("core/version.py", 'VERSION="2.0.0"\n'),
                ("Core/Version.py", 'VERSION="9.9.9"\n')])
            self.assertIn("error", got)

    def test_backslash_and_symlink_entries_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            got = self._extract(root, [
                ("core/version.py", 'VERSION="2.0.0"\n'),
                ("..\\evil.py", "x")])
            self.assertIn("error", got)
            zpath = root / "link.zip"
            with zipfile.ZipFile(zpath, "w") as arc:
                arc.writestr("core/version.py",
                             'VERSION="2.0.0"\n')
                info = zipfile.ZipInfo("link.py")
                info.external_attr = 0o120777 << 16
                arc.writestr(info, "/etc/passwd")
            with mock.patch.object(
                    updater_stage, "_staging_dir",
                    lambda: root / "staging2"):
                got = updater_stage._extract_staged(
                    zpath, "2.0.0")
            self.assertIn("error", got)

    def test_extracted_total_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            got = self._extract(root, [
                ("core/version.py", 'VERSION="2.0.0"\n'),
                ("big.bin", b"\0" * 100000)], cap=1000)
            self.assertIn("error", got)


class StageInventoryShapes(unittest.TestCase):
    def _stage(self, root, extracted, notes="ok"):
        info = {"version": "2.0.0",
                "url": "https://example.com/u.zip",
                "sha256": "a" * 64, "notes": notes}
        with mock.patch.object(updater_stage, "_policy_refusal",
                               return_value=None), \
                mock.patch.object(updater_stage, "metered_state",
                                  return_value="unmetered"), \
                mock.patch.object(
                    updater_stage, "_download_resumable",
                    return_value=None), \
                mock.patch.object(updater_stage, "_sha256_of",
                                  return_value="a" * 64):
            return updater_stage._download_and_stage_impl(
                info, extract=lambda dest, version: extracted,
                staging_dir=root)

    def test_empty_and_traversal_inventory_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for files in ({}, {"../evil.py": "b" * 64},
                          {"core/x.py": "not-a-hash"},
                          {".env": "b" * 64}):
                got = self._stage(root, {"files": files})
                self.assertEqual(got["state"], "error", got)
                self.assertFalse(
                    (root / "staged.json").exists(), got)

    def test_marker_notes_and_bundle_shapes_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            got = self._stage(
                root,
                {"files": {"core/version.py": "b" * 64},
                 "bundle": {"evil": 1}, "kind": "x" * 5000},
                notes="hi\u202e" + "x" * 100000)
            self.assertEqual(got["state"], "staged", got)
            marker = json.loads(
                (root / "staged.json").read_text(
                    encoding="utf-8"))
            self.assertNotIn("\u202e", marker["notes"])
            self.assertLessEqual(len(marker["notes"]), 4000)
            self.assertNotIn("bundle", marker)
            self.assertLessEqual(len(marker.get("kind", "")), 128)


class PendingOfferStale(unittest.TestCase):
    def test_pending_stale_or_inventoryless_is_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            staging = root / "update_staging"
            (staging / "0.9.0").mkdir(parents=True)
            marker = staging / "staged.json"
            marker.write_text(json.dumps(
                {"version": "0.9.0",
                 "files": {"core/version.py": "b" * 64}}),
                encoding="utf-8")
            with mock.patch.object(
                    updater_pending, "_marker_path",
                    return_value=marker), \
                    mock.patch.object(
                        updater_pending, "_staging_dir",
                        return_value=staging), \
                    mock.patch.object(
                        updater_pending, "_frozen_windows",
                        return_value=False):
                self.assertIsNone(
                    updater_pending.pending_update())
                (staging / "2.0.0").mkdir()
                marker.write_text(json.dumps(
                    {"version": "2.0.0", "files": {}}),
                    encoding="utf-8")
                self.assertIsNone(
                    updater_pending.pending_update())

    def test_offer_stale_and_write_truthiness(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "update_offer.json").write_text(
                json.dumps({"version": "1.0.0"}),
                encoding="utf-8")
            self.assertIsNone(
                updater_quiet_check.read_offer(root))
            updater_quiet_check._write_offer(
                {"version": "2.0.0", "applies": "false",
                 "manual_install": "false", "notes": 123},
                updater_quiet_check._now(), root)
            offer = updater_quiet_check.read_offer(root)
            self.assertFalse(offer["applies"], offer)
            self.assertFalse(offer["manual_install"], offer)
            self.assertEqual(offer["notes"], "")


class ManifestMapConfinement(unittest.TestCase):
    def test_traversal_protected_junk_sha_and_dup_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "install_manifest.json"
            for files in ({"../evil.py": "a" * 64},
                          {".env": "a" * 64},
                          {"core/x.py": "junk"},
                          {"data/x.py": "a" * 64}):
                path.write_text(json.dumps({"files": files}),
                                encoding="utf-8")
                self.assertIsNone(
                    updater_manifest._read_manifest_map(root),
                    files)
            path.write_text(
                '{"files": {"core/x.py": "%s",'
                ' "core/x.py": "%s"}}' % ("a" * 64, "b" * 64),
                encoding="utf-8")
            self.assertIsNone(
                updater_manifest._read_manifest_map(root))

    def test_verify_ok_truthiness_and_problem_shapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = mock.Mock()
            for result in ({"ok": "false", "problems": []},
                           {"ok": True, "problems": "nope"},
                           {"ok": False, "problems": [1, 2]}):
                fake.verify_install_tree.return_value = result
                with mock.patch.dict(
                        "sys.modules",
                        {"core.health.integrity": fake}):
                    got = updater_manifest._verify_staged_manifest(
                        root)
                if result["ok"] is True:
                    self.assertIsNone(got)
                else:
                    self.assertIsNotNone(got)


class FrozenHonesty(unittest.TestCase):
    def test_frozen_download_version_shape_not_echoed(self):
        with mock.patch.object(updater_stage, "_frozen_windows",
                               return_value=True):
            got = updater_stage._download_and_stage_impl(
                {"version": {"evil": "x" * 5000}})
        self.assertEqual(got["state"], "needs_manual", got)
        self.assertNotIn("evil", got["message"])
        self.assertNotIn("version", got)


class TransportAndSigShapes(unittest.TestCase):
    def test_fragment_refused_and_no_https_downgrade(self):
        self.assertIsNotNone(updater_transport._transport_error(
            "https://example.com/feed.json#frag"))
        handler = updater_transport._UpdateRedirectHandler()
        req = mock.Mock()
        req.full_url = "https://example.com/feed.json"
        req._vyuk_redirect_chain = ()
        with self.assertRaises(Exception):
            handler.redirect_request(
                req, None, 302, "Found", {},
                "http://127.0.0.1/feed.json")

    def test_sig_url_before_query_and_oversize_refused(self):
        opener = _Opener(_Resp(b"x" * 5000))
        with mock.patch.object(updater_verify, "_opener_for",
                               return_value=opener):
            got = updater_verify._verify_feed_signature(
                "https://example.com/feed.json?x=1", b"{}")
        self.assertIsNotNone(got)
        self.assertEqual(
            opener.urls[0],
            "https://example.com/feed.json.sig?x=1")


if __name__ == "__main__":
    unittest.main()
