"""Phase 17.1 — seeing like a human (build plan §1).

Headless tests for the describe seam (core/vision_backend.py:
classify_kind / check_grounding / describe_image), the screen
meaning wiring (core/screen_qa.py), the cloud understanding
rung (core/click_anywhere_tool.py: gemini_understand_call),
the Qwen3-VL / Granite provisioner flip
(core/voice/local_assets_vlm.py) and the 17.1 voice tools
(core/phase17_tools.py).

Every test injects fakes, so nothing here loads a model,
captures a screen, or touches the network. The default (real)
providers are covered only by the Windows field check in the
plan (§10, Proofs 1A–1E) — never by this suite.
"""

import contextlib
import json
import os
import sys
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from core import screen_qa  # noqa: E402
from core import vision_backend as vb  # noqa: E402
from core.click_anywhere_tool import gemini_understand_call  # noqa: E402
from core import phase17_tools  # noqa: E402
from core.voice import local_assets_vlm as vlm_assets  # noqa: E402

_FAKE_JPEG = b"\xff\xd8\xff\xe0fake-jpeg-bytes"


# ---------------------------------------------------------------------------
# classify_kind
# ---------------------------------------------------------------------------

class ClassifyKindTestCase(unittest.TestCase):
    def test_question_wording_wins(self):
        self.assertEqual(
            vb.classify_kind("what does this chart show?"), "chart")
        self.assertEqual(
            vb.classify_kind("what does this diagram mean?"), "diagram")
        self.assertEqual(
            vb.classify_kind("what is in this photo?"), "photo")
        self.assertEqual(
            vb.classify_kind("read this handwriting for me"),
            "handwriting")
        self.assertEqual(
            vb.classify_kind("what does this document say?"),
            "document")

    def test_dense_digits_few_controls_reads_like_a_chart(self):
        self.assertEqual(
            vb.classify_kind("what is this?",
                             ocr_text="42 17 99 3 8",
                             control_names=["OK (Button)"]),
            "chart")

    def test_no_text_no_controls_reads_like_a_photo(self):
        self.assertEqual(
            vb.classify_kind("what is this?", ocr_text="",
                             control_names=[]),
            "photo")

    def test_unknown_when_nothing_names_a_kind(self):
        self.assertEqual(
            vb.classify_kind("what is the total?",
                             ocr_text="Total amount: $42.00",
                             control_names=["Save (Button)"]),
            "unknown")

    def test_never_raises(self):
        # All-empty evidence hits the "no text, no controls" hint
        # (reads like a photo) — the point is a valid kind, never
        # a crash.
        self.assertIn(vb.classify_kind(None, None, None),
                      vb.KINDS + ("unknown",))


# ---------------------------------------------------------------------------
# check_grounding
# ---------------------------------------------------------------------------

class CheckGroundingTestCase(unittest.TestCase):
    def test_grounded_number_passes(self):
        result = vb.check_grounding(
            "Revenue is 42.", ocr_text="Revenue 42\nCost 17")
        self.assertTrue(result["grounded"])
        self.assertEqual(result["grounding_fraction"], 1.0)
        self.assertEqual(result["ungrounded_claims"], [])

    def test_ungrounded_number_is_listed(self):
        result = vb.check_grounding(
            "Revenue is 99.", ocr_text="Revenue 42\nCost 17")
        self.assertFalse(result["grounded"])
        self.assertEqual(result["grounding_fraction"], 0.0)
        # The reported claim keeps its prose punctuation ("99.");
        # the check is on the normalised number.
        self.assertTrue(any(
            vb._normalise_number(claim) == "99"
            for claim in result["ungrounded_claims"]))

    def test_quoted_name_grounded_by_overlap(self):
        result = vb.check_grounding(
            'The "Pay Now" button is at the bottom.',
            ocr_text="Welcome\n",
            control_names=["Pay Now (Button)"])
        self.assertTrue(result["grounded"])

    def test_handwriting_is_never_marked_grounded(self):
        result = vb.check_grounding(
            "Buy milk [unclear] tomorrow.",
            ocr_text="Buy milk tomorrow", kind="handwriting")
        self.assertFalse(result["grounded"])
        self.assertIn("handwriting", result["note"])

    def test_no_claims_is_grounded_vacuous(self):
        result = vb.check_grounding(
            "A bar chart going up.", ocr_text="Revenue 42")
        self.assertTrue(result["grounded"])
        self.assertEqual(result["grounding_fraction"], 1.0)
        self.assertIn("no checkable claims", result["note"])


# ---------------------------------------------------------------------------
# describe_image — the ladder, with stubbed local + cloud rungs
# ---------------------------------------------------------------------------

def _stub_describe(text, ok=True):
    def describe(_image_bytes, _prompt):
        return {"ok": ok, "text": text if ok else "",
                "reason": "" if ok else "weights-missing",
                "detail": "" if ok else "no weights on disk",
                "inference_s": 0.1}
    return describe


def _stub_read_page(text, ok=True):
    def read_page(_image_bytes, **_kwargs):
        return {"ok": ok, "text": text if ok else "",
                "reason": "" if ok else "weights-missing",
                "detail": "" if ok else "no weights on disk"}
    return read_page


class DescribeImageTestCase(unittest.TestCase):
    def test_grounded_local_answer_is_spoken_as_fact(self):
        with mock.patch.object(vb, "describe", _stub_describe(
                "Revenue is 42, cost is 17.")):
            result = vb.describe_image(
                _FAKE_JPEG, "what does this chart show?",
                ocr_text="Revenue 42\nCost 17")
        self.assertTrue(result["ok"])
        self.assertEqual(result["rung"], "local-vlm")
        self.assertEqual(result["kind"], "chart")
        self.assertTrue(result["grounded"])
        self.assertEqual(result["confidence"], "high")
        self.assertIn("Revenue is 42", result["text"])
        self.assertNotIn("seems to show", result["text"])

    def test_all_numbers_ungrounded_refuses_local_text(self):
        with mock.patch.object(vb, "describe", _stub_describe(
                "Revenue is 99, cost is 88.")):
            result = vb.describe_image(
                _FAKE_JPEG, "what does this chart show?",
                ocr_text="Revenue 42\nCost 17")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "grounding-refused")
        self.assertEqual(result["rung"], "ocr-only")
        self.assertEqual(result["text"], "Revenue 42\nCost 17")
        self.assertTrue(any(
            vb._normalise_number(claim) == "99"
            for claim in result["ungrounded_claims"]))

    def test_partially_ungrounded_is_hedged_not_refused(self):
        with mock.patch.object(vb, "describe", _stub_describe(
                "Revenue is 42 and profit is 99.")):
            result = vb.describe_image(
                _FAKE_JPEG, "what does this chart show?",
                ocr_text="Revenue 42\nCost 17")
        self.assertTrue(result["ok"])
        self.assertTrue(result["text"].startswith(
            "The picture seems to show: "))
        self.assertFalse(result["grounded"])
        self.assertEqual(result["confidence"], "medium")

    def test_cloud_rung_answers_when_local_cannot(self):
        cloud = lambda _b, _p: ("The chart rises through the year.",
                                None)
        with mock.patch.object(vb, "describe",
                               _stub_describe("", ok=False)):
            result = vb.describe_image(
                _FAKE_JPEG, "what does this chart show?",
                ocr_text="Revenue 42", cloud_describe=cloud)
        self.assertTrue(result["ok"])
        self.assertEqual(result["rung"], "cloud")
        self.assertIn("rises through the year", result["text"])

    def test_cloud_rung_refuses_all_ungrounded_numbers(self):
        # The D3 rule applies to the cloud rung exactly as to the
        # local one: invented numbers are refused, not hedged.
        cloud = lambda _b, _p: ("Revenue is 99.", None)
        with mock.patch.object(vb, "describe",
                               _stub_describe("", ok=False)):
            result = vb.describe_image(
                _FAKE_JPEG, "what does this chart show?",
                ocr_text="Revenue 42", cloud_describe=cloud)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "grounding-refused")
        self.assertEqual(result["rung"], "ocr-only")
        self.assertEqual(result["text"], "Revenue 42")

    def test_no_rung_at_all_falls_back_to_ocr_then_cannot_tell(self):
        with mock.patch.object(vb, "describe",
                               _stub_describe("", ok=False)):
            ocr_only = vb.describe_image(
                _FAKE_JPEG, "what is this?", ocr_text="Revenue 42")
            self.assertTrue(ocr_only["ok"])
            self.assertEqual(ocr_only["rung"], "ocr-only")
            self.assertEqual(ocr_only["text"], "Revenue 42")
            cannot_tell = vb.describe_image(
                _FAKE_JPEG, "what is this?", ocr_text="")
            self.assertFalse(cannot_tell["ok"])
            self.assertEqual(cannot_tell["reason"], "cannot-tell")

    def test_handwriting_spoken_with_uncertainty_marks(self):
        with mock.patch.object(vb, "describe", _stub_describe(
                "Buy milk [unclear] tomorrow.")):
            result = vb.describe_image(
                _FAKE_JPEG, "read this note", kind="handwriting",
                ocr_text="Buy milk tomorrow")
        self.assertTrue(result["ok"])
        self.assertEqual(result["rung"], "local-vlm")
        self.assertFalse(result["grounded"])
        self.assertEqual(result["confidence"], "low")
        self.assertIn("[unclear]", result["text"])
        self.assertNotIn("seems to show", result["text"])

    def test_document_kind_goes_to_granite_first(self):
        with mock.patch.object(vb, "read_page", _stub_read_page(
                "Invoice total 42.")):
            with mock.patch.object(
                    vb, "describe",
                    _stub_describe("should not be called")):
                result = vb.describe_image(
                    _FAKE_JPEG, "what does this document say?",
                    ocr_text="Invoice total 42")
        self.assertTrue(result["ok"])
        self.assertEqual(result["rung"], "local-document")
        self.assertEqual(result["kind"], "document")

    def test_file_bytes_use_the_same_seam(self):
        # Proof 1E: file bytes (not a screen capture) flow
        # through describe_image unchanged.
        file_bytes = (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
        with mock.patch.object(vb, "describe", _stub_describe(
                "A photo of a cat.")):
            result = vb.describe_image(
                file_bytes, "what is in this photo?",
                ocr_text="")
        self.assertTrue(result["ok"])
        self.assertEqual(result["rung"], "local-vlm")
        self.assertEqual(result["kind"], "photo")

    def test_empty_image_never_raises(self):
        result = vb.describe_image(b"", "what is this?")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "empty-image")


# ---------------------------------------------------------------------------
# screen meaning wiring
# ---------------------------------------------------------------------------

class ScreenMeaningTestCase(unittest.TestCase):
    def _answer(self, question, describe_stub, ocr_text="Revenue 42\nCost 17"):
        return screen_qa.answer_screen_question(
            question,
            capture=lambda: _FAKE_JPEG,
            ocr=lambda _data: (ocr_text, ""),
            window=lambda: "Sheet — Excel",
            controls=lambda: [],
            describe_image_fn=describe_stub)

    def test_meaning_section_appended_with_rung_named(self):
        def describe_stub(image_bytes, question, kind=None,
                          ocr_text="", control_names=None,
                          cloud_describe=None):
            self.assertEqual(image_bytes, _FAKE_JPEG)
            self.assertEqual(kind, "chart")
            return {"ok": True, "text": "Revenue (42) exceeds cost (17).",
                    "rung": "local-vlm", "grounded": True,
                    "grounding_fraction": 1.0,
                    "ungrounded_claims": [],
                    "grounding_note": "every claim grounded",
                    "timings": {"vlm_ms": 12.0}}

        answer = self._answer("what does this chart show?",
                              describe_stub)
        self.assertIn("Revenue 42", answer)  # OCR lines stay
        self.assertIn(
            "What it means (from the on-device vision model, "
            "reading this as a chart):", answer)
        self.assertIn("Revenue (42) exceeds cost (17).", answer)

    def test_describe_mode_never_runs_the_vlm(self):
        called = []
        def describe_stub(*_args, **_kwargs):
            called.append(True)
            return {"ok": True, "text": "x", "rung": "local-vlm",
                    "grounded": True, "timings": {}}

        answer = self._answer("", describe_stub)
        self.assertEqual(called, [])
        self.assertIn("Revenue 42", answer)

    def test_no_image_bytes_means_no_meaning_section(self):
        evidence = {"image_bytes": b"", "ocr_text": "Revenue 42",
                    "controls": []}
        section = screen_qa._meaning_answer(
            "what does this chart show?", evidence, [], [])
        self.assertEqual(section, "")

    def test_ocr_only_result_adds_nothing(self):
        def describe_stub(*_args, **_kwargs):
            return {"ok": True, "text": "Revenue 42",
                    "rung": "ocr-only", "grounded": True,
                    "timings": {}}

        answer = self._answer("what does this chart show?",
                              describe_stub)
        self.assertNotIn("What it means", answer)


# ---------------------------------------------------------------------------
# Cloud understanding rung (injected opener — no network)
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _n=-1):
        return self._payload


def _gemini_payload(text):
    return json.dumps({
        "candidates": [{"content": {"parts": [{"text": text}]}}],
    }).encode("utf-8")


class GeminiUnderstandTestCase(unittest.TestCase):
    def test_returns_plain_text_from_the_same_call_shape(self):
        seen = {}

        def opener(req, timeout=None):
            seen["url"] = req.full_url
            seen["auth"] = req.get_header("Authorization")
            return _FakeResponse(_gemini_payload(
                "A bar chart rising through the year."))

        with mock.patch("core.gemini_oauth.get_access_token",
                        return_value="tok"):
            text, error = gemini_understand_call(
                _FAKE_JPEG, "What does this chart show?",
                opener=opener)
        self.assertIsNone(error)
        self.assertEqual(text, "A bar chart rising through the year.")
        self.assertIn("gemini-2.0-flash", seen["url"])
        self.assertEqual(seen["auth"], "Bearer tok")

    def test_not_signed_in_sends_nothing(self):
        def opener(_req, timeout=None):
            raise AssertionError("no request should be made")

        with mock.patch("core.gemini_oauth.get_access_token",
                        return_value=None):
            text, error = gemini_understand_call(
                _FAKE_JPEG, "What is this?", opener=opener)
        self.assertIsNone(text)
        self.assertIn("not signed in", error)

    def test_http_error_is_an_error_not_a_crash(self):
        import urllib.error

        def opener(_req, timeout=None):
            raise urllib.error.HTTPError(
                "https://example.invalid", 429, "Too Many Requests",
                {}, None)

        with mock.patch("core.gemini_oauth.get_access_token",
                        return_value="tok"):
            text, error = gemini_understand_call(
                _FAKE_JPEG, "What is this?", opener=opener)
        self.assertIsNone(text)
        self.assertIn("429", error)


# ---------------------------------------------------------------------------
# Provisioner flip (stubbed download + tier gate)
# ---------------------------------------------------------------------------

class ProvisionerFlipTestCase(unittest.TestCase):
    def setUp(self):
        # The worktree's data/models may already hold real model
        # files (hand-placed weights); the provisioner tests must
        # not depend on that — point MODELS_DIR at an empty temp
        # dir for every test in this class.
        import tempfile
        from pathlib import Path

        self._tmp = tempfile.TemporaryDirectory()
        self._models_patch = mock.patch.object(
            vlm_assets, "MODELS_DIR", Path(self._tmp.name))
        self._models_patch.start()

    def tearDown(self):
        self._models_patch.stop()
        self._tmp.cleanup()

    def _stub_download(self, files):
        def download_file(url, dest, emit, label, cancel_event):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"{}" if dest.suffix == ".json"
                             else b"x" * 16)
            return None
        return download_file

    def _stub_sha(self, pins):
        def sha256_of(path):
            return pins.get(path.name, "0" * 64)
        return sha256_of

    def test_tier_gate_refuses_without_consent(self):
        with mock.patch.object(vlm_assets, "vlm_tier_allowed",
                               return_value=False), \
                mock.patch.object(vlm_assets, "download_file") as dl, \
                mock.patch.object(vlm_assets, "qwen3_vlm_ready",
                                  return_value=False):
            lines = vlm_assets.ensure_qwen3_vlm_assets(
                lambda _line: None, consented=False)
        dl.assert_not_called()
        self.assertTrue(any("not downloading" in line for line in lines))

    def test_consented_download_bypasses_tier_gate(self):
        pins = {
            vlm_assets.QWEN3_VL_MODEL_FILE:
                vlm_assets.QWEN3_VL_MODEL_SHA256,
            vlm_assets.QWEN3_VL_MMPROJ_FILE:
                vlm_assets.QWEN3_VL_MMPROJ_SHA256,
        }
        with mock.patch.object(vlm_assets, "vlm_tier_allowed",
                               return_value=False), \
                mock.patch.object(vlm_assets, "download_file",
                                  side_effect=self._stub_download(None)), \
                mock.patch.object(vlm_assets, "sha256_of",
                                  side_effect=self._stub_sha(pins)), \
                mock.patch.object(vlm_assets, "qwen3_vlm_ready",
                                  side_effect=[False, True]):
            lines = vlm_assets.ensure_qwen3_vlm_assets(
                lambda _line: None, consented=True)
        self.assertTrue(any("Qwen3-VL-2B) ready" in line
                            for line in lines))

    def test_ensure_vlm_assets_delegates_to_qwen3(self):
        with mock.patch.object(
                vlm_assets, "ensure_qwen3_vlm_assets",
                return_value=["ok"]) as ensure_qwen3:
            lines = vlm_assets.ensure_vlm_assets(lambda _line: None)
        ensure_qwen3.assert_called_once()
        _args, kwargs = ensure_qwen3.call_args
        self.assertFalse(kwargs.get("consented", True))
        self.assertEqual(lines, ["ok"])

    def test_granite_download_verifies_each_onnx_file(self):
        pins = {rel.split("/")[-1]: sha
                for rel, _size, sha in vlm_assets.GRANITE_FILES}
        seen_urls = []

        def download_file(url, dest, emit, label, cancel_event):
            seen_urls.append(url)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"{}" if dest.suffix == ".json"
                             else b"x" * 16)
            return None

        with mock.patch.object(vlm_assets, "vlm_tier_allowed",
                               return_value=False), \
                mock.patch.object(vlm_assets, "download_file",
                                  side_effect=download_file), \
                mock.patch.object(vlm_assets, "sha256_of",
                                  side_effect=self._stub_sha(pins)), \
                mock.patch("core.vision_backend.granite_ready",
                          side_effect=[False, True]):
            lines = vlm_assets.ensure_granite_assets(
                lambda _line: None, consented=True)
        self.assertTrue(any("Granite-Docling-258M) ready" in line
                            for line in lines))
        self.assertEqual(len(seen_urls), 8)  # six ONNX + two meta

    def test_sha_mismatch_deletes_and_reports(self):
        with mock.patch.object(vlm_assets, "vlm_tier_allowed",
                               return_value=False), \
                mock.patch.object(vlm_assets, "download_file",
                                  side_effect=self._stub_download(None)), \
                mock.patch.object(vlm_assets, "sha256_of",
                                  return_value="0" * 64), \
                mock.patch.object(vlm_assets, "qwen3_vlm_ready",
                                  return_value=False):
            lines = vlm_assets.ensure_qwen3_vlm_assets(
                lambda _line: None, consented=True)
        self.assertTrue(any("integrity check" in line for line in lines))
        self.assertFalse(any("ready." in line for line in lines))


# ---------------------------------------------------------------------------
# 17.1 voice tools
# ---------------------------------------------------------------------------

class Phase17ToolsTestCase(unittest.TestCase):
    def setUp(self):
        self._saved = dict(phase17_tools._PHASE17_INJECT)
        phase17_tools._PHASE17_INJECT["vision"] = {
            "vision_status": lambda: {
                "qwen3-vl-2b": {"ready": False,
                                "missing": ["Qwen3-VL-2B-Instruct-Q4_K_M.gguf"]},
                "granite-docling-258m": {"ready": False, "missing": ["onnx"]},
            },
            "qwen3_vlm_status": lambda: {"ready": False, "tier": "balanced"},
            "request_vlm_download": lambda kind: {
                "started": True, "status": "downloading",
                "reason": "downloading"},
            "vlm_download_status": lambda kind: {"status": "idle",
                                                 "error": ""},
        }

    def tearDown(self):
        phase17_tools._PHASE17_INJECT.clear()
        phase17_tools._PHASE17_INJECT.update(self._saved)

    def test_vision_status_names_the_degraded_path(self):
        result = json.loads(phase17_tools.vision_status_handler())
        self.assertTrue(result["ok"])
        self.assertIn("not downloaded yet", result["message"])
        self.assertIn("OCR", result["message"])
        self.assertIn("~1.45 GB", result["message"])

    def test_vision_download_starts_and_states_size(self):
        result = json.loads(
            phase17_tools.vision_download_handler("qwen3"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "downloading")
        self.assertIn("~1.45 GB", result["message"])
        self.assertIn("resumes", result["message"])

    def test_vision_download_refuses_unknown_kind(self):
        result = json.loads(
            phase17_tools.vision_download_handler("llama"))
        self.assertFalse(result["ok"])

    def test_vision_download_ready_when_already_on_disk(self):
        phase17_tools._PHASE17_INJECT["vision"][
            "request_vlm_download"] = lambda kind: {
                "started": False, "status": "ready",
                "reason": "already on disk"}
        result = json.loads(
            phase17_tools.vision_download_handler("granite"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "ready")
        self.assertIn("already downloaded", result["message"])


if __name__ == "__main__":
    unittest.main()
