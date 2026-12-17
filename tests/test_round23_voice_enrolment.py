from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from core.voice_lock import VoiceLock
from core.wake_bakeoff import ScoredClip, evaluate_head
from core.wake_enrolment import CustomWakeEnrolment, evaluate_custom_phrase
from core.wake_verifier import VerifierGate
from core.voice import wake_model as wm
from core.voice import wake_synth as ws
from core.voice.wake_features import FEATURE_DIM, write_wav_16k


def _emb(index=0, dim=32):
    vector = [0.0] * dim
    vector[index] = 1.0
    return vector


def _clip(seed, seconds=0.9, level=6000):
    rng = np.random.default_rng(seed)
    return (rng.normal(0, level, int(seconds * 16000))).astype(np.int16)


class VoiceLockQualityTests(unittest.TestCase):
    def test_degenerate_embedding_never_enrols_or_verifies(self):
        lock = VoiceLock()
        self.assertFalse(lock.enrol("owner", [0.5]))
        self.assertFalse(lock.enrol("owner", [1.0, 0.0]))
        self.assertFalse(lock.enrolled("owner"))
        self.assertTrue(lock.enrol("owner", _emb()))
        self.assertEqual(lock.verify("owner", [99.0])["status"],
                         "unavailable")

    def test_speaker_id_shapes_refuse_without_raising(self):
        lock = VoiceLock()
        for bad in ("", " owner", "x" * 65, None, ["owner"], 7):
            self.assertFalse(lock.enrol(bad, _emb()), bad)
            self.assertFalse(lock.enrolled(bad), bad)
            self.assertFalse(lock.forget(bad), bad)
            self.assertEqual(lock.verify(bad, _emb())["status"],
                             "not-enrolled", bad)

    def test_tiny_threshold_never_verifies_stranger(self):
        lock = VoiceLock(threshold=0.001)
        self.assertTrue(lock.enrol("owner", _emb()))
        self.assertEqual(lock.verify("owner", _emb())["status"],
                         "unavailable")

    def test_failed_attempts_lock_and_correct_is_refused(self):
        now = [1000.0]
        lock = VoiceLock(clock=lambda: now[0])
        lock.enrol("owner", _emb(0))
        for _ in range(4):
            self.assertEqual(lock.verify("owner", _emb(1))["status"],
                             "rejected")
        self.assertEqual(lock.verify("owner", _emb(0))["status"],
                         "verified")
        for _ in range(5):
            result = lock.verify("owner", _emb(1))
        self.assertEqual(result["status"], "locked")
        self.assertEqual(lock.verify("owner", _emb(0))["status"],
                         "locked")
        now[0] += 599.0
        self.assertEqual(lock.verify("owner", _emb(1))["status"],
                         "locked")
        now[0] += 2.0
        self.assertEqual(lock.verify("owner", _emb(0))["status"],
                         "verified")

    def test_forget_and_reenrol_clear_lockout(self):
        lock = VoiceLock(clock=lambda: 0.0)
        lock.enrol("owner", _emb(0))
        for _ in range(5):
            lock.verify("owner", _emb(1))
        self.assertEqual(lock.verify("owner", _emb(0))["status"],
                         "locked")
        self.assertTrue(lock.forget("owner"))
        self.assertEqual(lock.verify("owner", _emb(0))["status"],
                         "not-enrolled")
        lock.enrol("owner", _emb(1))
        self.assertEqual(lock.verify("owner", _emb(1))["status"],
                         "verified")


class EnrolmentRecordTests(unittest.TestCase):
    def test_whitespace_variant_of_existing_phrase_refused(self):
        enrolment = CustomWakeEnrolment(phrase="hey  vyuk")
        self.assertEqual(enrolment.phrase, "hey vyuk")
        self.assertFalse(enrolment.is_valid)

    def test_apostrophe_only_words_refused(self):
        self.assertFalse(CustomWakeEnrolment(phrase="a ' b").is_valid)
        self.assertTrue(
            CustomWakeEnrolment(phrase="don't stop").is_valid)

    def test_broken_record_fields_are_errors_not_crashes(self):
        for kwargs in ({"utterances": "5"}, {"utterances": 5.5},
                       {"utterances": True},
                       {"utterances": float("nan")},
                       {"distance_m": -3}, {"distance_m": float("inf")},
                       {"accent": "x" * 100}):
            enrolment = CustomWakeEnrolment(phrase="ok computer",
                                            **kwargs)
            self.assertFalse(enrolment.is_valid, kwargs)
            self.assertFalse(enrolment.evaluable, kwargs)
        self.assertFalse(CustomWakeEnrolment(phrase=None).is_valid)

    def test_audio_flag_cannot_be_claimed(self):
        enrolment = CustomWakeEnrolment(phrase="ok computer",
                                        audio_stored_here=True)
        self.assertFalse(enrolment.audio_stored_here)

    def test_infinite_negative_hours_never_ships(self):
        enrolment = CustomWakeEnrolment(phrase="ok computer",
                                        utterances=5)
        clips = [ScoredClip(0.99, True, 1.5)] * 20
        for hours in (float("inf"), float("nan"), True, "10"):
            result = evaluate_custom_phrase(
                enrolment, clips, 0.5, "corpus", hours)
            self.assertFalse(result.shipped, hours)
            self.assertIn("not-measured", result.reason)

    def test_out_of_range_clip_scores_refused(self):
        enrolment = CustomWakeEnrolment(phrase="ok computer",
                                        utterances=5)
        clips = [ScoredClip(5.0, True, 1.5)] * 20
        with self.assertRaises(ValueError):
            evaluate_custom_phrase(enrolment, clips, 0.5, "corpus", 10)
        with self.assertRaises(ValueError):
            evaluate_head("CUSTOM", [ScoredClip(0.9, "yes")],
                          0.5, "corpus", 10)


class VerifierGateTests(unittest.TestCase):
    def test_zero_threshold_refused_at_construction(self):
        with self.assertRaises(ValueError):
            VerifierGate(verifier=lambda window: 0.0,
                         verifier_threshold=0.0)

    def test_stale_verifier_score_never_confirms(self):
        gate = VerifierGate(verifier=lambda window: 0.9,
                            verifier_threshold=0.5, window_s=1.5)
        self.assertTrue(gate.confirm(0.9, fired_at=10.0, now=11.0))
        self.assertFalse(gate.confirm(0.9, fired_at=10.0, now=12.0))
        self.assertFalse(gate.confirm(0.9, fired_at=10.0, now=9.0))
        self.assertFalse(gate.confirm(0.9, fired_at=float("nan"),
                                      now=11.0))
        self.assertFalse(gate.confirm(0.9, fired_at=10.0))
        self.assertEqual(gate.decide(True, 0.9, fired_at=10.0,
                                     now=99.0), "suppressed")

    def test_combined_estimate_rejects_bools(self):
        gate = VerifierGate(verifier=object())
        with self.assertRaises(ValueError):
            gate.combined_false_accept_estimate(True, True)


class DatasetQualityTests(unittest.TestCase):
    def _negatives(self):
        return [_clip(100 + i) for i in range(8)]

    def test_silent_tiny_and_clipped_positives_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            silent = [np.zeros(16000, dtype=np.int16)] * 5
            with self.assertRaises(ValueError):
                ws.build_dataset("ok computer", silent,
                                 self._negatives(), Path(tmp) / "a",
                                 provenance="wav-files")
            tiny = [_clip(i, seconds=0.01) for i in range(5)]
            with self.assertRaises(ValueError):
                ws.build_dataset("ok computer", tiny,
                                 self._negatives(), Path(tmp) / "b",
                                 provenance="wav-files")
            clipped = [np.full(16000, 32767, dtype=np.int16)
                       for _ in range(5)]
            with self.assertRaises(ValueError):
                ws.build_dataset("ok computer", clipped,
                                 self._negatives(), Path(tmp) / "c",
                                 provenance="wav-files")

    def test_identical_copies_do_not_meet_the_bar(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                ws.build_dataset("ok computer", [_clip(1)] * 5,
                                 self._negatives(), Path(tmp) / "a",
                                 provenance="wav-files")

    def test_same_clip_both_classes_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            positives = [_clip(i) for i in range(5)]
            negatives = self._negatives()
            negatives[0] = positives[0]
            with self.assertRaises(ValueError):
                ws.build_dataset("ok computer", positives, negatives,
                                 Path(tmp) / "a",
                                 provenance="wav-files")

    def test_nan_float_clips_refused_plainly(self):
        with tempfile.TemporaryDirectory() as tmp:
            clips = [np.full(16000, np.nan) for _ in range(5)]
            with self.assertRaises(ValueError):
                ws.build_dataset("ok computer", clips,
                                 self._negatives(), Path(tmp) / "a",
                                 provenance="wav-files")

    def test_bad_wav_named_not_raw(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            (src / "positives").mkdir(parents=True)
            (src / "negatives").mkdir(parents=True)
            for i in range(5):
                write_wav_16k(src / "positives" / f"p{i}.wav",
                              _clip(i))
            for i in range(8):
                write_wav_16k(src / "negatives" / f"n{i}.wav",
                              _clip(100 + i))
            (src / "positives" / "broken.wav").write_bytes(b"junk")
            with self.assertRaises(ValueError) as ctx:
                ws.build_dataset_from_wavs("ok computer", src,
                                           Path(tmp) / "out")
            self.assertIn("broken.wav", str(ctx.exception))


class ModelStoreTests(unittest.TestCase):
    def _saved(self, tmp, slug="ok_computer"):
        model = wm.WakeModel()
        card = wm.WakeModelCard(phrase="ok computer", slug=slug,
                                threshold=0.7)
        return model.save(Path(tmp), card)

    def test_blank_sha_and_evaluated_claim_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            model_path, card_path = self._saved(tmp)
            data = json.loads(card_path.read_text())
            data["sha256"] = ""
            data["evaluated_section10"] = "false"
            data["voices"] = "af_heart"
            card_path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                wm.WakeModel.load(model_path)

    def test_card_strictness(self):
        card = wm.WakeModelCard.from_dict({
            "phrase": "ok computer", "slug": "ok_computer",
            "threshold": 0.7, "evaluated_section10": "false"})
        self.assertFalse(card.evaluated_section10)
        with self.assertRaises(ValueError):
            wm.WakeModelCard.from_dict({
                "phrase": "ok computer", "slug": "ok_computer",
                "threshold": 0.7, "voices": "af_heart"})
        with self.assertRaises(ValueError):
            wm.WakeModelCard.from_dict({
                "phrase": "ok computer", "slug": "../evil",
                "threshold": 0.7})

    def test_damaged_weights_refused_at_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for slug, w1 in (
                    ("bad_shape", np.zeros((10, 48), dtype=np.float32)),
                    ("nan_weights", np.full((FEATURE_DIM, 48), np.nan,
                                            dtype=np.float32))):
                model_path = tmp / f"{slug}.npz"
                np.savez(model_path, w1=w1,
                         b1=np.zeros(48, dtype=np.float32),
                         w2=np.zeros((48, 1), dtype=np.float32),
                         b2=np.zeros(1, dtype=np.float32))
                card = wm.WakeModelCard(
                    phrase="ok computer", slug=slug, threshold=0.7,
                    sha256=hashlib.sha256(
                        model_path.read_bytes()).hexdigest())
                (tmp / f"{slug}.card.json").write_text(
                    json.dumps(card.to_dict()))
                with self.assertRaises(ValueError, msg=slug):
                    wm.WakeModel.load(model_path)

    def test_slug_traversal_refused_everywhere(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            store = tmp / "store"
            store.mkdir()
            self._saved(tmp, slug="evil")
            with self.assertRaises(ValueError):
                wm.set_active("../evil", directory=store)
            with self.assertRaises(ValueError):
                wm.delete_model("../evil", directory=store)
            self.assertTrue((tmp / "evil.npz").is_file())

    def test_pointer_with_nan_threshold_is_no_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "active.json").write_text(
                '{"slug": "ok_computer", "threshold": NaN}')
            self.assertIsNone(wm.get_active(Path(tmp)))

    def test_delete_model_removes_files_and_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self._saved(tmp)
            wm.set_active("ok_computer", directory=tmp)
            self.assertTrue(wm.delete_model("ok_computer",
                                            directory=tmp))
            self.assertFalse((tmp / "ok_computer.npz").exists())
            self.assertFalse((tmp / "ok_computer.card.json").exists())
            self.assertIsNone(wm.get_active(tmp))
            self.assertFalse(wm.delete_model("ok_computer",
                                             directory=tmp))

    def test_scorer_nan_score_and_nan_clock_never_fire(self):
        model = wm.WakeModel()
        model.w1[:] = np.nan
        scorer = wm.StreamingWakeScorer(model, threshold=0.7)
        loud = np.full(16000, 20000, dtype=np.int16)
        self.assertFalse(scorer.feed(loud, now=100.0))
        self.assertIsNone(scorer.last_score)
        scorer2 = wm.StreamingWakeScorer(wm.WakeModel(),
                                         threshold=0.0001)
        self.assertFalse(scorer2.feed(loud, now=float("nan")))


if __name__ == "__main__":
    unittest.main()
