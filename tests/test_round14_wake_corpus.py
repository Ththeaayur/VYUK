import json
import math
import threading
import time
import unittest

import numpy as np

from core.room_calibration import (
    RoomProfile,
    calibrate_room,
    effective_wake_threshold,
    noise_floor_from_silence,
    recommended_gain_db,
)
from core.voice import wake_word as ww
from core.voice.wake_model import (
    StreamingWakeScorer,
    WakeModel,
    WakeModelCard,
    set_active,
)
from core.wake_verifier import VerifierGate

WORDS = ["via oak", "hey via oak"]


class SimulatedFinalCorpusTests(unittest.TestCase):
    def test_corpus_fire_and_silence(self):
        corpus = [
            ("via oak", "via oak"),
            ("hey via oak", "hey via oak"),
            ("hey via oak open chrome", "hey via oak"),
            ("via oak [unk] [unk]", "via oak"),
            ("[unk] via oak", None),
            ("[unk] hey via oak", None),
            ("[unk] [unk] via oak", None),
            ("hey via", None),
            ("via", None),
            ("hey oak", None),
            ("via oakland", None),
            ("hey via oakland", None),
            ("via via oak", "via oak"),
            ("hey hey via oak", "hey via oak"),
            ("via oak via oak", "via oak"),
            ("hey via oak hey via oak", "hey via oak"),
            ("[unk] via oak hey via oak", "hey via oak"),
            ("", None),
            ("[unk]", None),
        ]
        for text, expected in corpus:
            with self.subTest(text=text):
                result = ww._match_from_result({"text": text}, WORDS)
                self.assertEqual(result, expected)

    def test_legacy_matcher_same_glued_unk_rule(self):
        self.assertIsNone(ww._match_wake_phrase("[unk] via oak", WORDS))
        self.assertIsNone(ww._match_wake_phrase("[unk] hey via oak", WORDS))
        self.assertEqual(
            ww._match_wake_phrase("hey via oak.", WORDS), "hey via oak")
        self.assertEqual(
            ww._match_wake_phrase("well hey via oak please", WORDS),
            "hey via oak")
        self.assertIsNone(ww._match_wake_phrase("via oakland", WORDS))


class _FakeRecognizer:
    def __init__(self, script):
        self.script = list(script)
        self.partial = ""
        self.reset_count = 0

    def AcceptWaveform(self, pcm):
        kind, text = self.script.pop(0)
        if kind == "partial":
            self.partial = text
            return False
        self.final = text
        return True

    def PartialResult(self):
        return json.dumps({"partial": self.partial})

    def Result(self):
        return json.dumps({"text": self.final, "result": [
            {"word": w, "conf": 0.9} for w in self.final.split()]})

    def FinalResult(self):
        return json.dumps({"text": getattr(self, "final", "")})

    def Reset(self):
        self.reset_count += 1
        self.partial = ""


def _spotter(script, partial_fire=False):
    spotter = ww._VoskSpotter.__new__(ww._VoskSpotter)
    spotter.wake_words = list(WORDS)
    spotter._recognizer = _FakeRecognizer(script)
    spotter._partial_fire = partial_fire
    spotter._last_partial = None
    return spotter


class PartialMatchTests(unittest.TestCase):
    def test_partials_never_fire_by_default(self):
        spotter = _spotter([
            ("partial", "hey via oak"),
            ("partial", "hey via oak"),
            ("final", "[unk] [unk]"),
        ])
        self.assertIsNone(spotter.accept(b"\x00\x00"))
        self.assertIsNone(spotter.accept(b"\x00\x00"))
        self.assertIsNone(spotter.accept(b"\x00\x00"))

    def test_stable_partial_experiment_strictness(self):
        spotter = _spotter([
            ("partial", "hey via"),
            ("partial", "hey via oak"),
            ("partial", "hey via oak"),
        ], partial_fire=True)
        self.assertIsNone(spotter.accept(b"\x00\x00"))
        self.assertIsNone(spotter.accept(b"\x00\x00"))
        self.assertEqual(spotter.accept(b"\x00\x00"), "hey via oak")

    def test_stable_partial_rejects_glued_and_embedded(self):
        for text in ("[unk] hey via oak", "hey via oak please",
                     "well hey via oak"):
            spotter = _spotter([
                ("partial", text), ("partial", text)], partial_fire=True)
            self.assertIsNone(spotter.accept(b"\x00\x00"))
            self.assertIsNone(spotter.accept(b"\x00\x00"))


class AltPhraseTests(unittest.TestCase):
    def setUp(self):
        self._orig = ww.config.wake_phrase_alt

    def tearDown(self):
        ww.config.wake_phrase_alt = self._orig

    def test_alt_phrase_normalized_to_matchable_form(self):
        for alt in ("hey  computer", "  Hey   Computer  ",
                    "Hey, Computer!"):
            ww.config.wake_phrase_alt = alt
            detector = ww.WakeWordDetector()
            self.assertIn("hey computer", detector.wake_words)
            self.assertEqual(
                ww._match_wake_phrase("hey computer", detector.wake_words),
                "hey computer")

    def test_alt_phrase_unk_and_duplicate_never_join_grammar(self):
        for alt in ("[unk]", "hey [unk]", "Via  Oak"):
            ww.config.wake_phrase_alt = alt
            detector = ww.WakeWordDetector()
            self.assertEqual(detector.wake_words, WORDS)
        ww.config.wake_phrase_alt = "[unk]"
        detector = ww.WakeWordDetector()
        self.assertTrue(detector.wake_phrase_alt_error)


class SensitivityTests(unittest.TestCase):
    def test_cadence_prior_ceiling_keeps_onset_contrast(self):
        for sens in (0.25, 0.5, 1.0, 2.0, 4.0):
            detector = ww.WakeWordDetector(sensitivity=sens)
            self.assertLessEqual(
                detector.cadence_prior_max,
                detector.cadence_recent_min * 0.5)
        detector = ww.WakeWordDetector(sensitivity=1.0)
        self.assertEqual(detector.cadence_prior_max, 0.08)
        self.assertEqual(detector.cadence_burst_level, 0.18)

    def test_steady_tv_level_cannot_satisfy_cadence_at_max_slider(self):
        detector = ww.WakeWordDetector(sensitivity=2.0)
        level = 0.15
        self.assertGreater(level, detector.cadence_burst_level)
        self.assertFalse(
            level < detector.cadence_prior_max
            and level > detector.cadence_recent_min)


class ThresholdValidationTests(unittest.TestCase):
    def test_scorer_refuses_thresholds_that_fire_on_noise(self):
        model = WakeModel()
        for bad in (0.0, -1.0, float("nan"), float("inf"), 1.5, True,
                    "loud", None):
            with self.subTest(threshold=bad):
                if bad is None:
                    scorer = StreamingWakeScorer(model, threshold=None)
                    self.assertEqual(scorer.threshold, model.threshold)
                else:
                    with self.assertRaises(ValueError):
                        StreamingWakeScorer(model, threshold=bad)

    def test_card_and_pointer_thresholds_validated(self):
        with self.assertRaises(ValueError):
            WakeModelCard.from_dict(
                {"phrase": "hey computer", "slug": "x",
                 "threshold": float("nan")})
        with self.assertRaises(ValueError):
            WakeModel(threshold=0.0)
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "x.npz").write_bytes(b"stub")
            with self.assertRaises(ValueError):
                set_active("x", threshold=float("nan"), directory=tmp)

    def test_scorer_reset_keeps_refractory(self):
        model = WakeModel()
        model.w1[:] = 0
        model.b1[:] = 0
        model.w2[:] = 0
        model.b2[:] = 10.0
        scorer = StreamingWakeScorer(model, threshold=0.7)
        pcm = np.zeros(16000, dtype=np.int16)
        self.assertTrue(scorer.feed(pcm, now=1000.0))
        scorer.reset()
        self.assertFalse(scorer.feed(pcm, now=1001.0))
        self.assertTrue(scorer.feed(pcm, now=1003.0))


class _FakeAudio:
    sample_rate_in = 16000

    def __init__(self):
        self.chunks = []
        self.mic_level = 0.0
        self.is_playing = False

    def get_recent_mic_audio(self, seconds=2.0):
        return list(self.chunks)


class _MarkerSpotter:
    def __init__(self):
        self.reset_count = 0

    def accept(self, pcm):
        samples = np.frombuffer(pcm, dtype=np.int16)
        if samples.size and int(samples[0]) == 777:
            return "hey via oak"
        return None

    def reset(self):
        self.reset_count += 1


class DisabledBacklogTests(unittest.TestCase):
    def test_phrase_spoken_while_disabled_never_fires_late(self):
        detector = ww.WakeWordDetector()
        audio = _FakeAudio()
        spotter = _MarkerSpotter()
        detector._arm_spotter = lambda: spotter
        detector._arm_custom_model = lambda: None
        fires = []
        detector.on_wake = lambda: fires.append(time.monotonic())
        quiet = np.zeros(1600, dtype=np.int16)
        phrase = np.full(1600, 777, dtype=np.int16)
        audio.chunks = [quiet]
        detector.enabled = True
        detector.start(audio)
        try:
            time.sleep(0.4)
            detector.enabled = False
            time.sleep(0.3)
            audio.chunks = [quiet, phrase]
            time.sleep(0.3)
            detector.enabled = True
            time.sleep(0.5)
            self.assertEqual(fires, [])
            audio.chunks = [quiet, phrase, phrase.copy()]
            deadline = time.monotonic() + 3.0
            while not fires and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(len(fires), 1)
        finally:
            detector.enabled = False
            detector.stop()

    def test_disable_discards_post_wake_and_epoch_voids_stale_fire(self):
        detector = ww.WakeWordDetector()
        detector._running = True
        detector.enabled = True
        epoch = detector._enable_epoch
        fires = []
        detector.on_wake = lambda: fires.append(1)
        self.assertTrue(detector._fire_wake(None, None, 0.0, epoch=epoch))
        self.assertIsNotNone(detector._post_wake_at)
        detector.enabled = False
        self.assertEqual(detector._post_wake_at, 0.0)
        detector.enabled = True
        self.assertFalse(detector._fire_wake(None, None, 0.0, epoch=epoch))
        self.assertEqual(len(fires), 1)


class CalibrationHonestyTests(unittest.TestCase):
    def test_infinite_samples_never_set_floor_or_gain(self):
        silence = [0.01] * 10 + [float("inf")] * 10
        self.assertAlmostEqual(noise_floor_from_silence(silence), 0.01)
        self.assertTrue(math.isfinite(recommended_gain_db(
            [float("inf")] * 10)))
        self.assertEqual(recommended_gain_db([float("inf")] * 10), 0.0)
        self.assertEqual(
            effective_wake_threshold(float("inf"), 0.008), 0.008)
        self.assertEqual(
            effective_wake_threshold(0.01, float("inf")), 0.032)

    def test_stored_profile_numbers_sanitized(self):
        profile = RoomProfile.from_dict({
            "device_id": "mic1",
            "gain_db": float("nan"),
            "wake_threshold_rms": float("inf"),
            "noise_floor_rms": -1.0,
            "noise_floor_dbfs": "loud",
        })
        self.assertEqual(profile.gain_db, 0.0)
        self.assertEqual(profile.wake_threshold_rms, 0.008)
        self.assertIsNone(profile.noise_floor_rms)
        self.assertIsNone(profile.noise_floor_dbfs)

    def test_calibrate_with_garbage_stays_finite(self):
        profile = calibrate_room(
            device_id="mic1",
            sweep_rms=[float("inf"), float("nan")],
            silence_rms=[float("inf")] * 10)
        self.assertTrue(math.isfinite(profile.gain_db))
        self.assertTrue(math.isfinite(profile.wake_threshold_rms))


class VerifierScoreTests(unittest.TestCase):
    def test_broken_verifier_scores_never_confirm(self):
        gate = VerifierGate(verifier=lambda window: 0.9,
                            verifier_threshold=0.5)
        for bad in (float("nan"), float("inf"), -0.1, 1.1, True,
                    "0.9x", None):
            with self.subTest(score=bad):
                self.assertFalse(gate.confirm(bad))
        self.assertTrue(gate.confirm(0.9))
        with self.assertRaises(ValueError):
            gate.combined_false_accept_estimate(float("inf"), 0.1)


if __name__ == "__main__":
    unittest.main()
