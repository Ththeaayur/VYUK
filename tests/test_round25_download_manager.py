import gzip
import hashlib
import io
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import core.power_policy as power_policy
import core.senses_wifi as senses_wifi
from core.desktop import control_files
from core.desktop.control_plus_files import _download_lock_for, download_file
from core.resilience import resilience_offline as ro
from core.voice import local_assets, local_assets_proxy as lap


class Resp:
    def __init__(self, body, headers=None, status=200, url=None):
        self._body = io.BytesIO(body)
        self.headers = headers or {}
        self.status = status
        self._url = url

    def read(self, n=-1):
        return self._body.read(n)

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ControlDownloadTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.resp = None
        opener = mock.Mock()
        opener.open = lambda req, timeout=None: self.resp
        patches = [
            mock.patch.object(senses_wifi, "_guarded_addresses",
                              return_value=(None, [])),
            mock.patch.object(senses_wifi, "_stamp_target",
                              lambda req, url, addrs: None),
            mock.patch.object(senses_wifi, "_build_guarded_opener",
                              return_value=opener),
            mock.patch.object(power_policy, "current_policy",
                              return_value={}),
            mock.patch.object(power_policy, "downloads_allowed",
                              return_value=True),
            mock.patch.object(power_policy, "downloads_still_allowed",
                              return_value=True),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def serve(self, body, headers=None, url=None):
        merged = {"Content-Length": str(len(body))}
        merged.update(headers or {})
        self.resp = Resp(body, merged, url=url)

    def test_html_destination_is_not_a_captive_portal(self):
        body = b"<html><body>hi</body></html>"
        self.serve(body, {"Content-Type": "text/html"})
        dest = self.dir / "page.html"
        out = download_file("https://x.test/page.html", str(dest))
        self.assertIn("Downloaded", out)
        self.assertEqual(dest.read_bytes(), body)

    def test_html_body_for_binary_destination_still_refused(self):
        body = b"<html><body>sign in</body></html>"
        self.serve(body, {"Content-Type": "text/html"})
        dest = self.dir / "setup.exe"
        out = download_file("https://x.test/setup.exe", str(dest))
        self.assertIn("Refused", out)
        self.assertFalse(dest.exists())

    def test_empty_download_is_disclosed(self):
        self.serve(b"")
        dest = self.dir / "empty.bin"
        out = download_file("https://x.test/empty.bin", str(dest))
        self.assertIn("empty (0 bytes)", out)
        self.assertTrue(dest.exists())

    def test_gzip_body_is_decoded_and_disclosed(self):
        self.serve(gzip.compress(b"hello world"),
                   {"Content-Encoding": "gzip"})
        dest = self.dir / "data.bin"
        out = download_file("https://x.test/data.bin", str(dest))
        self.assertEqual(dest.read_bytes(), b"hello world")
        self.assertIn("gzip-encoded", out)

    def test_undecodable_encoding_refused(self):
        self.serve(b"hello", {"Content-Encoding": "br"})
        dest = self.dir / "data.bin"
        out = download_file("https://x.test/data.bin", str(dest))
        self.assertIn("br encoding", out)
        self.assertFalse(dest.exists())

    def test_negative_content_length_is_unknown_not_truncation(self):
        self.serve(b"hello", {"Content-Length": "-5"})
        dest = self.dir / "neg.bin"
        out = download_file("https://x.test/neg.bin", str(dest))
        self.assertIn("Downloaded", out)
        self.assertEqual(dest.read_bytes(), b"hello")

    def test_disposition_name_used_and_traversal_stripped(self):
        self.serve(b"hello", {
            "Content-Disposition":
                'attachment; filename="../../report.pdf"'})
        out = download_file("https://x.test/download?id=3", str(self.dir))
        self.assertIn("report.pdf", out)
        self.assertEqual((self.dir / "report.pdf").read_bytes(), b"hello")
        self.assertFalse((self.dir.parent / "report.pdf").exists())

    def test_percent_encoded_and_reserved_names_cleaned(self):
        self.serve(b"hello")
        out = download_file("https://x.test/my%20file.pdf", str(self.dir))
        self.assertTrue((self.dir / "my file.pdf").exists(), out)
        self.serve(b"hello")
        out = download_file("https://x.test/CON.txt", str(self.dir))
        self.assertTrue((self.dir / "_CON.txt").exists(), out)

    def test_redirect_final_name_and_host_disclosed(self):
        self.serve(b"hello", url="https://cdn.test/real-name.pdf")
        out = download_file("https://x.test/get?id=9", str(self.dir))
        self.assertTrue((self.dir / "real-name.pdf").exists(), out)
        self.assertIn("redirected to cdn.test", out)

    def test_non_string_destination_refused(self):
        self.serve(b"hello")
        out = download_file("https://x.test/a.bin", 123)
        self.assertIn("destination as text", out)
        self.assertFalse(Path("123").exists())

    def test_overwrite_string_false_does_not_replace(self):
        dest = self.dir / "keep.bin"
        dest.write_bytes(b"old")
        self.serve(b"hello")
        out = download_file("https://x.test/keep.bin", str(dest),
                            overwrite="false")
        self.assertIn("already exists", out)
        self.assertEqual(dest.read_bytes(), b"old")

    def test_overwrite_true_rescues_previous_file(self):
        dest = self.dir / "keep.bin"
        dest.write_bytes(b"old")
        rescued = self.dir / "rescued.bin"

        def fake_rescue(victim):
            Path(victim).replace(rescued)
            return rescued

        self.serve(b"hello")
        with mock.patch.object(control_files, "_rescue_overwrite_victim",
                               fake_rescue):
            out = download_file("https://x.test/keep.bin", str(dest),
                                overwrite=True)
        self.assertEqual(dest.read_bytes(), b"hello")
        self.assertEqual(rescued.read_bytes(), b"old")
        self.assertIn("previous file was moved", out)

    def test_disk_preflight_refuses_before_writing(self):
        self.serve(b"x" * 100)
        dest = self.dir / "big.bin"
        usage = mock.Mock(free=10)
        with mock.patch.object(shutil, "disk_usage", return_value=usage):
            out = download_file("https://x.test/big.bin", str(dest))
        self.assertIn("only 10 bytes are free", out)
        self.assertFalse(dest.exists())
        self.assertFalse((self.dir / "big.bin.part").exists())

    def test_disk_full_mid_download_names_partial(self):
        class BoomResp(Resp):
            def read(self, n=-1):
                if self._body.tell() == 0:
                    return self._body.read(3)
                raise OSError(28, "No space left on device")

        self.resp = BoomResp(b"hello world", {"Content-Length": "11"})
        dest = self.dir / "big.bin"
        out = download_file("https://x.test/big.bin", str(dest))
        self.assertIn("big.bin.part", out)
        self.assertIn("nothing was saved as", out)
        self.assertFalse(dest.exists())

    def test_duplicate_download_to_same_destination_refused(self):
        dest = self.dir / "dup.bin"
        lock = _download_lock_for(dest)
        self.assertTrue(lock.acquire(blocking=False))
        try:
            self.serve(b"hello")
            out = download_file("https://x.test/dup.bin", str(dest))
        finally:
            lock.release()
        self.assertIn("already in progress", out)
        self.assertFalse(dest.exists())

    def test_destination_appearing_mid_download_not_overwritten(self):
        dest = self.dir / "race.bin"

        class RacingResp(Resp):
            def read(self, n=-1):
                chunk = super().read(n)
                if chunk and not dest.exists():
                    dest.write_bytes(b"someone else")
                return chunk

        self.resp = RacingResp(b"hello", {"Content-Length": "5"})
        out = download_file("https://x.test/race.bin", str(dest))
        self.assertIn("appeared while downloading", out)
        self.assertEqual(dest.read_bytes(), b"someone else")
        self.assertTrue((self.dir / "race.bin.part").exists())


class ResumableTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.queue = []
        patcher = mock.patch.object(
            ro.urllib.request, "urlopen",
            lambda req, timeout=None: self.queue.pop(0))
        patcher.start()
        self.addCleanup(patcher.stop)
        policy = mock.patch.object(power_policy, "downloads_allowed",
                                   return_value=True)
        policy.start()
        self.addCleanup(policy.stop)
        current = mock.patch.object(power_policy, "current_policy",
                                    return_value={})
        current.start()
        self.addCleanup(current.stop)

    def test_truncated_body_is_error_and_resume_completes(self):
        dest = self.dir / "f.bin"
        self.queue.append(Resp(b"hel", {"Content-Length": "11"}))
        verdict = ro.download_resumable("https://x.test/f", str(dest))
        self.assertEqual(verdict["status"], "error")
        self.assertEqual(verdict["bytes_written"], 3)
        self.assertEqual(dest.read_bytes(), b"hel")
        self.queue.append(Resp(
            b"lo world",
            {"Content-Length": "8", "Content-Range": "bytes 3-10/11"},
            status=206))
        verdict = ro.download_resumable("https://x.test/f", str(dest))
        self.assertEqual(verdict["status"], "complete")
        self.assertEqual(dest.read_bytes(), b"hello world")

    def test_206_without_content_range_restarts_fresh(self):
        dest = self.dir / "f.bin"
        dest.write_bytes(b"hello ")
        self.queue.append(Resp(b"hello world", {"Content-Length": "11"},
                               status=206))
        self.queue.append(Resp(b"hello world", {"Content-Length": "11"}))
        verdict = ro.download_resumable("https://x.test/f", str(dest))
        self.assertEqual(verdict["status"], "complete")
        self.assertEqual(dest.read_bytes(), b"hello world")

    def test_206_wrong_content_range_restarts_fresh(self):
        dest = self.dir / "f.bin"
        dest.write_bytes(b"hello ")
        self.queue.append(Resp(
            b"world",
            {"Content-Length": "5", "Content-Range": "bytes 0-4/11"},
            status=206))
        self.queue.append(Resp(b"hello world", {"Content-Length": "11"}))
        verdict = ro.download_resumable("https://x.test/f", str(dest))
        self.assertEqual(verdict["status"], "complete")
        self.assertEqual(dest.read_bytes(), b"hello world")

    def test_malformed_hash_refused_before_download(self):
        dest = self.dir / "f.bin"
        dest.write_bytes(b"keep me")
        verdict = ro.download_resumable(
            "https://x.test/f", str(dest), expected_sha256="not-a-hash")
        self.assertEqual(verdict["status"], "error")
        self.assertEqual(dest.read_bytes(), b"keep me")
        self.assertEqual(self.queue, [])

    def test_prefixed_uppercase_hash_accepted(self):
        dest = self.dir / "f.bin"
        digest = hashlib.sha256(b"hello").hexdigest().upper()
        self.queue.append(Resp(b"hello", {"Content-Length": "5"}))
        verdict = ro.download_resumable(
            "https://x.test/f", str(dest),
            expected_sha256="sha256:" + digest)
        self.assertEqual(verdict["status"], "complete")
        self.assertTrue(verdict["sha256_ok"])

    def test_416_with_matching_hash_is_complete(self):
        dest = self.dir / "f.bin"
        dest.write_bytes(b"hello")

        def raise416(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 416, "range",
                                         {}, None)

        with mock.patch.object(ro.urllib.request, "urlopen", raise416):
            verdict = ro.download_resumable(
                "https://x.test/f", str(dest),
                expected_sha256=hashlib.sha256(b"hello").hexdigest())
        self.assertEqual(verdict["status"], "complete")
        self.assertTrue(verdict["sha256_ok"])

    def test_416_with_mismatching_hash_drops_file(self):
        dest = self.dir / "f.bin"
        dest.write_bytes(b"hello world!")

        def raise416(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 416, "range",
                                         {}, None)

        with mock.patch.object(ro.urllib.request, "urlopen", raise416):
            verdict = ro.download_resumable(
                "https://x.test/f", str(dest),
                expected_sha256=hashlib.sha256(b"hello").hexdigest())
        self.assertEqual(verdict["status"], "hash-mismatch")
        self.assertFalse(dest.exists())

    def test_max_bytes_refuses_declared_and_streamed_overage(self):
        dest = self.dir / "f.bin"
        self.queue.append(Resp(b"x" * 100, {"Content-Length": "100"}))
        verdict = ro.download_resumable("https://x.test/f", str(dest),
                                        max_bytes=10)
        self.assertEqual(verdict["status"], "error")
        self.assertFalse(dest.exists())
        self.queue.append(Resp(b"x" * 100, {}))
        verdict = ro.download_resumable("https://x.test/f", str(dest),
                                        max_bytes=10)
        self.assertEqual(verdict["status"], "error")
        self.assertFalse(dest.exists())

    def test_encoded_body_refused_partial_kept(self):
        dest = self.dir / "f.bin"
        dest.write_bytes(b"partial")
        self.queue.append(Resp(b"hello", {"Content-Length": "5",
                                          "Content-Encoding": "gzip"}))
        verdict = ro.download_resumable("https://x.test/f", str(dest))
        self.assertEqual(verdict["status"], "error")
        self.assertEqual(dest.read_bytes(), b"partial")

    def test_portal_body_keeps_prior_partial(self):
        dest = self.dir / "f.bin"
        dest.write_bytes(b"partial")
        body = b"<html>captive portal - sign in to wi-fi</html>"
        self.queue.append(Resp(body, {"Content-Length": str(len(body)),
                                      "Content-Type": "text/html"}))
        verdict = ro.download_resumable("https://x.test/f", str(dest))
        self.assertEqual(verdict["status"], "error")
        self.assertEqual(dest.read_bytes(), b"partial")

    def test_bad_shapes_refused(self):
        verdict = ro.download_resumable("https://x.test/f", str(self.dir))
        self.assertEqual(verdict["status"], "error")
        verdict = ro.download_resumable(123, str(self.dir / "f.bin"))
        self.assertEqual(verdict["status"], "error")
        verdict = ro.download_resumable("https://x.test/f",
                                        str(self.dir / "f.bin"),
                                        max_bytes=True)
        self.assertEqual(verdict["status"], "error")


class AssetDownloadTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.lines = []
        for target, value in (
                ("current_policy", {}),
                ("downloads_allowed", True),
                ("downloads_still_allowed", True)):
            patcher = mock.patch.object(power_policy, target,
                                        return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def opener(self, resp):
        fake = mock.Mock()
        fake.open = lambda req, timeout=None: resp
        return fake

    def test_206_without_content_range_restarts_fresh(self):
        dest = self.dir / "model.gguf"
        (self.dir / "model.gguf.part").write_bytes(b"hello ")
        resps = [Resp(b"hello world", {"Content-Length": "11"},
                      status=206),
                 Resp(b"hello world", {"Content-Length": "11"})]
        fake = mock.Mock()
        fake.open = lambda req, timeout=None: resps.pop(0)
        err = lap._download_once("https://x.test/model.gguf", dest,
                                 self.lines.append, "model", opener=fake)
        self.assertIsNone(err, err)
        self.assertEqual(dest.read_bytes(), b"hello world")

    def test_empty_body_not_promoted(self):
        dest = self.dir / "model.gguf"
        err = lap._download_once(
            "https://x.test/model.gguf", dest, self.lines.append,
            "model",
            opener=self.opener(Resp(b"", {"Content-Length": "0"})))
        self.assertIn("arrived empty", err)
        self.assertFalse(dest.exists())

    def test_known_size_short_read_keeps_part(self):
        dest = self.dir / "model.gguf"
        with mock.patch.object(lap, "_known_download_bytes",
                               return_value=11):
            err = lap._download_once(
                "https://x.test/model.gguf", dest, self.lines.append,
                "model", opener=self.opener(Resp(b"hello", {})))
        self.assertIn("stopped before it finished", err)
        self.assertFalse(dest.exists())
        self.assertEqual(
            (self.dir / "model.gguf.part").read_bytes(), b"hello")

    def test_portal_body_keeps_prior_part(self):
        dest = self.dir / "model.gguf"
        part = self.dir / "model.gguf.part"
        part.write_bytes(b"partial")
        body = b"<html>captive portal - sign in to wi-fi</html>"
        err = lap._download_once(
            "https://x.test/model.gguf", dest, self.lines.append,
            "model",
            opener=self.opener(Resp(
                body, {"Content-Length": str(len(body)),
                       "Content-Type": "text/html"})))
        self.assertIn("sign-in page", err)
        self.assertEqual(part.read_bytes(), b"partial")
        self.assertFalse(dest.exists())

    def test_duplicate_asset_download_refused(self):
        dest = self.dir / "model.gguf"
        with lap._ACTIVE_DOWNLOADS_GUARD:
            lock = lap._ACTIVE_DOWNLOADS.setdefault(
                str(dest), __import__("threading").Lock())
        self.assertTrue(lock.acquire(blocking=False))
        try:
            err = lap.download_file("https://x.test/model.gguf", dest,
                                    self.lines.append, "model")
        finally:
            lock.release()
        self.assertIn("already in progress", err)

    def test_served_by_records_final_redirect_host(self):
        dest = self.dir / "model.gguf"
        recorded = []
        resp = Resp(b"hello", {"Content-Length": "5"},
                    url="https://cdn.test/model.gguf")
        with mock.patch.object(lap, "_open_response",
                               return_value=resp), \
                mock.patch.object(local_assets, "_progress_begin",
                                  lambda *a, **k: None), \
                mock.patch.object(local_assets, "_progress_update",
                                  lambda *a, **k: None), \
                mock.patch.object(local_assets, "_record_served_by",
                                  recorded.append):
            err = lap._download_once(
                "https://x.test/model.gguf", dest, self.lines.append,
                "model", progress_asset="brain",
                opener=self.opener(resp))
        self.assertIsNone(err, err)
        self.assertEqual(recorded, ["cdn.test"])


if __name__ == "__main__":
    unittest.main()
