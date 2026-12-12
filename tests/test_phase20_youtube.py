"""Phase 20 Part 4 — YouTube: upload (API path), show-before-live
gate, scope/quota refusals, Studio fallback, read-back
(build plan §4).

Headless tests for core/youtube_upload.py with an injected fake
YouTube service — no network, no Google account, no real upload.
The confirm function is injected too, so the Y-C gate (no upload
without an exact-privacy confirmation) is tested as a fail-before /
pass-after on the library itself.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from core import youtube_upload as yu  # noqa: E402


class _FakeInsertRequest:
    def __init__(self, service, part, body, media_body):
        self.service = service
        self.part = part
        self.body = body
        self.media_body = media_body
        self.chunks = 0

    def next_chunk(self):
        self.chunks += 1
        if self.service.fail_next == "quota":
            raise Exception("quotaExceeded: the quota is out")
        if self.service.fail_next == "no-id":
            return None, {}
        return None, {"id": self.service.next_id}


class _FakeListRequest:
    def __init__(self, service, part, video_id):
        self.service = service
        self.part = part
        self.video_id = video_id

    def execute(self):
        return self.service.list_response


class _FakeThumbRequest:
    def __init__(self, service):
        self.service = service

    def execute(self):
        self.service.thumb_set += 1
        return {}


class _FakeVideos:
    def __init__(self, service):
        self.service = service

    def insert(self, part, body, media_body):
        self.service.inserts.append((part, body, media_body))
        return _FakeInsertRequest(self.service, part, body, media_body)

    def list(self, part, id):
        return _FakeListRequest(self.service, part, id)


class _FakeThumbnails:
    def __init__(self, service):
        self.service = service

    def set(self, videoId, media_body):
        self.service.thumb_calls.append((videoId, media_body))
        return _FakeThumbRequest(self.service)


class _FakeService:
    def __init__(self):
        self.inserts = []
        self.thumb_calls = []
        self.thumb_set = 0
        self.next_id = "vid123"
        self.fail_next = None
        self.list_response = {"items": [{
            "snippet": {"title": "My cut"},
            "status": {"privacyStatus": "unlisted",
                       "uploadStatus": "processed"}}]}

    def videos(self):
        return _FakeVideos(self)

    def thumbnails(self):
        return _FakeThumbnails(self)


def _scope_ok():
    return True, True, ""


def _scope_missing():
    return True, False, ""


def _scope_signed_out():
    return False, False, "Not signed in"


def _confirm_yes(card):
    return True


def _confirm_no(card):
    return False


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.video = Path(self.tmp.name) / "cut.mp4"
        self.video.write_bytes(b"fake video bytes")
        self.quota = Path(self.tmp.name) / "quota.json"
        self.today = "2026-12-06"

    def _upload(self, service=None, title="My cut", **kw):
        kw.setdefault("scope_check", _scope_ok)
        kw.setdefault("confirm_fn", _confirm_yes)
        kw.setdefault("media_factory", lambda p: object())
        kw.setdefault("thumb_media_factory", lambda p: object())
        kw.setdefault("quota_path", str(self.quota))
        kw.setdefault("today", self.today)
        return yu.upload_video(str(self.video), title, **kw)


class TestUploadHappyPath(_Base):
    def test_api_upload_returns_id_url_and_records_quota(self):
        service = _FakeService()
        out = self._upload(service, client=service)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["video_id"], "vid123")
        self.assertEqual(out["url"],
                         "https://www.youtube.com/watch?v=vid123")
        self.assertEqual(out["privacy"], "unlisted")
        self.assertEqual(out["processing_status"], "processed")
        self.assertEqual(out["quota_remaining_estimate"], 8400)
        self.assertTrue(out["ledger_recorded"])
        ledger = json.loads(self.quota.read_text())
        self.assertEqual(len(ledger["inserts"]), 1)
        self.assertEqual(ledger["inserts"][0]["video_id"], "vid123")
        # The insert carried the exact shown payload.
        part, body, _media = service.inserts[0]
        self.assertEqual(part, "snippet,status")
        self.assertEqual(body["snippet"]["title"], "My cut")
        self.assertEqual(body["status"]["privacyStatus"], "unlisted")

    def test_public_upload_carries_public(self):
        service = _FakeService()
        service.list_response = {"items": [{
            "snippet": {"title": "My cut"},
            "status": {"privacyStatus": "public",
                       "uploadStatus": "processed"}}]}
        out = self._upload(service, client=service, privacy="public")
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["privacy"], "public")
        self.assertEqual(service.inserts[0][1]["status"]["privacyStatus"],
                         "public")

    def test_thumbnail_set_after_video_exists(self):
        service = _FakeService()
        thumb = Path(self.tmp.name) / "thumb.jpg"
        thumb.write_bytes(b"fake jpeg")
        out = self._upload(service, client=service,
                           thumbnail=str(thumb))
        self.assertTrue(out["ok"], out)
        self.assertEqual(service.thumb_set, 1)
        self.assertEqual(service.thumb_calls[0][0], "vid123")
        self.assertNotIn("thumbnail_note", out)

    def test_missing_thumbnail_warns_but_upload_stands(self):
        service = _FakeService()
        out = self._upload(service, client=service,
                           thumbnail=str(Path(self.tmp.name) / "nope.jpg"))
        self.assertTrue(out["ok"], out)
        self.assertIn("thumbnail_note", out)
        self.assertIn("not found", out["thumbnail_note"])


class TestShowBeforeLiveGate(_Base):
    def test_no_confirmation_means_no_upload(self):
        # Y-C, the important one: a refused confirmation uploads
        # nothing — the fake service records zero inserts.
        service = _FakeService()
        out = self._upload(service, client=service,
                           confirm_fn=_confirm_no)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "not-confirmed")
        self.assertEqual(service.inserts, [])
        self.assertFalse(self.quota.exists())

    def test_confirm_fn_sees_the_exact_card(self):
        seen = {}

        def _capture(card):
            seen.update(card)
            return True

        service = _FakeService()
        out = self._upload(service, client=service, confirm_fn=_capture)
        self.assertTrue(out["ok"], out)
        self.assertEqual(seen["title"], "My cut")
        self.assertEqual(seen["privacy"], "unlisted")
        self.assertIn("cut.mp4", seen["file"])


class TestScopeAndQuotaRefusals(_Base):
    def test_scope_missing_refuses_and_names_the_limit(self):
        service = _FakeService()
        out = self._upload(service, client=service,
                           scope_check=_scope_missing)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "scope-missing")
        self.assertIn("not enabled yet", out["reason"])
        self.assertIn("verified Google scope set", out["reason"])
        self.assertEqual(service.inserts, [])

    def test_signed_out_refuses(self):
        service = _FakeService()
        out = self._upload(service, client=service,
                           scope_check=_scope_signed_out)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "not-signed-in")
        self.assertEqual(service.inserts, [])

    def test_quota_out_refuses_with_the_number(self):
        # Y-D: 7 inserts today at 1,600 units = 11,200 spent of
        # 10,000 — the estimate is negative, so nothing is queued.
        ledger = {"inserts": [{"date": self.today, "video_id": "v%d" % i,
                               "cost": 1600} for i in range(7)]}
        self.quota.write_text(json.dumps(ledger))
        service = _FakeService()
        out = self._upload(service, client=service)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "quota-out")
        self.assertIn("-1200", out["reason"])
        self.assertEqual(service.inserts, [])

    def test_quota_error_from_the_api_is_a_refusal(self):
        service = _FakeService()
        service.fail_next = "quota"
        out = self._upload(service, client=service)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "quota-out")
        self.assertEqual(len(service.inserts), 1)  # attempted, refused
        self.assertFalse(self.quota.exists())  # failed: not ledgered

    def test_scope_check_runs_before_confirmation(self):
        # Pre-flight before the show: a missing scope must not even
        # ask the user to confirm an upload that cannot run.
        asked = []

        def _capture(card):
            asked.append(card)
            return True

        service = _FakeService()
        out = self._upload(service, client=service,
                           scope_check=_scope_missing,
                           confirm_fn=_capture)
        self.assertEqual(out["code"], "scope-missing")
        self.assertEqual(asked, [])


class TestVerifyReadBack(_Base):
    def test_mismatched_read_back_is_not_claimed(self):
        service = _FakeService()
        service.list_response = {"items": [{
            "snippet": {"title": "A different title"},
            "status": {"privacyStatus": "unlisted",
                       "uploadStatus": "processed"}}]}
        out = self._upload(service, client=service)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "verify-mismatch")
        self.assertEqual(out["video_id"], "vid123")

    def test_no_video_id_is_an_api_error(self):
        service = _FakeService()
        service.fail_next = "no-id"
        out = self._upload(service, client=service)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "api-error")


class TestStudioFallback(_Base):
    def test_studio_returns_a_drive_plan_without_scope_or_quota(self):
        # The Studio path needs no scope and no quota: even signed
        # out, it returns the plan (uploaded False — nothing exists
        # yet, the brain drives the clicks).
        service = _FakeService()
        out = self._upload(service, client=service, method="studio",
                           scope_check=_scope_signed_out)
        self.assertTrue(out["ok"], out)
        self.assertFalse(out["uploaded"])
        self.assertEqual(out["method"], "studio")
        self.assertEqual(len(out["steps"]), 8)
        self.assertIn("unlisted", out["steps"][6]["action"])
        self.assertEqual(service.inserts, [])

    def test_studio_plan_names_the_file_and_title(self):
        service = _FakeService()
        out = self._upload(service, client=service, method="studio")
        steps = " ".join(s["action"] for s in out["steps"])
        self.assertIn("cut.mp4", steps)
        self.assertIn("My cut", steps)
        self.assertIn("studio.youtube.com", out["studio_url"])


class TestVideoStatus(_Base):
    def test_read_back_reports_processing(self):
        service = _FakeService()
        service.list_response = {"items": [{
            "snippet": {"title": "My cut"},
            "status": {"privacyStatus": "private",
                       "uploadStatus": "uploaded"}}]}
        out = yu.video_status("vid123", client=service)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["privacy"], "private")
        self.assertEqual(out["processing_status"], "processing")

    def test_unknown_video_refuses(self):
        service = _FakeService()
        service.list_response = {"items": []}
        out = yu.video_status("nope", client=service)
        self.assertFalse(out["ok"])
        self.assertIn("No video", out["reason"])


class TestUploadStatusAndBadInput(_Base):
    def test_status_names_the_limit_when_scope_missing(self):
        out = yu.upload_status(scope_check=_scope_missing,
                               quota_path=str(self.quota),
                               today=self.today)
        self.assertTrue(out["ok"])
        self.assertTrue(out["signed_in"])
        self.assertFalse(out["has_upload_scope"])
        self.assertIn("not enabled yet", out["note"])
        self.assertIn("verified Google scope set", out["note"])

    def test_status_reports_quota_estimate(self):
        out = yu.upload_status(scope_check=_scope_ok,
                               quota_path=str(self.quota),
                               today=self.today)
        self.assertEqual(out["quota"]["remaining_estimate"], 10000)
        self.assertIn("10000", out["note"])

    def test_bad_inputs(self):
        service = _FakeService()
        self.assertEqual(self._upload(service, client=service,
                                      title="")["code"], "bad-input")
        self.assertEqual(self._upload(service, client=service,
                                      title="x" * 101)["code"],
                         "bad-input")
        self.assertEqual(self._upload(service, client=service,
                                      privacy="everyone")["code"],
                         "bad-input")
        self.assertEqual(self._upload(service, client=service,
                                      tags=["x" * 600])["code"],
                         "bad-input")
        out = yu.upload_video(str(Path(self.tmp.name) / "nope.mp4"),
                              "T", scope_check=_scope_ok,
                              confirm_fn=_confirm_yes)
        self.assertEqual(out["code"], "bad-input")


if __name__ == "__main__":
    unittest.main()
