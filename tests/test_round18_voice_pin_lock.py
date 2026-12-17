"""Round 18 CF: voice PIN and lock adversarial shapes.

Brute-force bounds on every PIN-checking surface, lock bypass
shapes across GUI/voice/profiles, PIN digits kept out of
history and typed brain sends, recovery honesty, and the
current none-plaintext envelope behaviour named as an open
owner call (proved here, not decided here).
"""

import base64
import datetime
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import profiles
from core import secrets_store
from core import voice_pin as vp
from core.voice_lock import VoiceLock


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="cf_pin_")
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name


class LimiterTests(_Tmp):
    def test_three_wrong_lock_the_correct_pin_out(self):
        vp.set_voice_pin(self.dir, "2468")
        for guess in ("1000", "1001", "1002"):
            self.assertFalse(vp.check_voice_pin(self.dir, guess))
        self.assertFalse(vp.check_voice_pin(self.dir, "2468"))
        self.assertGreater(vp.pin_lock_seconds_remaining(self.dir), 0)
        self.assertLessEqual(
            vp.pin_lock_seconds_remaining(self.dir), vp.LOCK_SECONDS)

    def test_lock_expires_and_success_resets_budget(self):
        vp.set_voice_pin(self.dir, "2468")
        start = 1_700_000_000.0
        for guess in ("1000", "1001", "1002"):
            self.assertFalse(
                vp.check_voice_pin(self.dir, guess, now_epoch=start))
        self.assertFalse(vp.check_voice_pin(
            self.dir, "2468", now_epoch=start + vp.LOCK_SECONDS - 1))
        self.assertTrue(vp.check_voice_pin(
            self.dir, "2468", now_epoch=start + vp.LOCK_SECONDS + 1))
        self.assertFalse(vp.check_voice_pin(
            self.dir, "1000", now_epoch=start + vp.LOCK_SECONDS + 2))
        self.assertTrue(vp.check_voice_pin(
            self.dir, "2468", now_epoch=start + vp.LOCK_SECONDS + 3))

    def test_locked_attempts_do_not_extend_the_lock(self):
        vp.set_voice_pin(self.dir, "2468")
        start = 1_700_000_000.0
        for guess in ("1000", "1001", "1002"):
            vp.check_voice_pin(self.dir, guess, now_epoch=start)
        for offset in (60, 300, 599):
            self.assertFalse(vp.check_voice_pin(
                self.dir, "1003", now_epoch=start + offset))
        self.assertTrue(vp.check_voice_pin(
            self.dir, "2468", now_epoch=start + vp.LOCK_SECONDS + 1))

    def test_guesses_with_no_pin_spend_no_budget(self):
        for guess in ("1000", "1001", "1002", "1003"):
            self.assertFalse(vp.check_voice_pin(self.dir, guess))
        vp.set_voice_pin(self.dir, "2468")
        self.assertTrue(vp.check_voice_pin(self.dir, "2468"))

    def test_budget_persists_in_a_state_file(self):
        vp.set_voice_pin(self.dir, "2468")
        vp.check_voice_pin(self.dir, "1000")
        vp.check_voice_pin(self.dir, "1001")
        state = json.loads(pathlib.Path(
            self.dir, vp.ATTEMPTS_FILENAME).read_text())
        self.assertEqual(state["failed"], 2)
        self.assertNotIn("2468", json.dumps(state))

    def test_corrupt_attempts_file_fails_closed_bounded(self):
        vp.set_voice_pin(self.dir, "2468")
        path = pathlib.Path(self.dir, vp.ATTEMPTS_FILENAME)
        path.write_text("not json")
        old = 1_700_000_000.0
        os.utime(path, (old, old))
        self.assertFalse(vp.check_voice_pin(
            self.dir, "2468", now_epoch=old + 60))
        self.assertTrue(vp.check_voice_pin(
            self.dir, "2468", now_epoch=old + vp.LOCK_SECONDS + 1))

    def test_setting_a_new_pin_resets_the_lock(self):
        vp.set_voice_pin(self.dir, "2468")
        for guess in ("1000", "1001", "1002"):
            vp.check_voice_pin(self.dir, guess)
        vp.set_voice_pin(self.dir, "1357")
        self.assertTrue(vp.check_voice_pin(self.dir, "1357"))


class PhraseTests(_Tmp):
    def test_whole_utterance_only(self):
        self.assertEqual(vp.parse_voice_pin_phrase("voice PIN 2468"),
                         "2468")
        self.assertEqual(
            vp.parse_voice_pin_phrase("please unlock voice 2468."),
            "2468")
        self.assertIsNone(vp.parse_voice_pin_phrase(
            "remind me voice pin 2468 tomorrow"))
        self.assertIsNone(vp.parse_voice_pin_phrase(
            "do not say voice pin 2468"))
        self.assertIsNone(vp.parse_voice_pin_phrase(
            "voice pin 2468 and send the email"))
        self.assertIsNone(vp.parse_voice_pin_phrase("voice pin 246"))
        self.assertIsNone(vp.parse_voice_pin_phrase(
            "voice pin 246824682"))

    def test_spaced_and_unicode_digits_fold_to_ascii(self):
        self.assertEqual(
            vp.parse_voice_pin_phrase("voice pin 2 4 6 8"), "2468")
        self.assertEqual(vp.parse_voice_pin_phrase(
            "voice pin \u0662\u0664\u0666\u0668"), "2468")
        vp.set_voice_pin(self.dir, "\u0662\u0664\u0666\u0668")
        self.assertTrue(vp.check_voice_pin(self.dir, "2468"))

    def test_digit_lookalikes_cannot_be_set(self):
        with self.assertRaises(ValueError):
            vp.set_voice_pin(self.dir, "\u00b2\u00b2\u00b2\u00b2")
        self.assertEqual(vp.voice_pin_state(self.dir), "unset")

    def test_redaction_masks_anchored_and_embedded(self):
        self.assertEqual(vp.redact_voice_pin_phrase("voice PIN 2468"),
                         "voice PIN ****")
        masked = vp.redact_voice_pin_phrase(
            "remind me voice pin 2 4 6 8 tomorrow")
        self.assertNotIn("2468", masked)
        self.assertNotIn("2 4 6 8", masked)
        self.assertEqual(
            vp.redact_voice_pin_phrase("call mum at 2468"),
            "call mum at 2468")


class StorageTests(_Tmp):
    def test_write_replaces_loose_permissions_and_symlink(self):
        target = pathlib.Path(self.dir, "elsewhere.bin")
        target.write_bytes(b"keep me")
        link = pathlib.Path(self.dir, vp.PIN_FILENAME)
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        vp.set_voice_pin(self.dir, "2468")
        self.assertEqual(target.read_bytes(), b"keep me")
        self.assertFalse(link.is_symlink())
        if os.name == "posix":
            self.assertEqual(link.stat().st_mode & 0o777, 0o600)

    def test_corrupt_store_is_named_corrupt_not_unset(self):
        pathlib.Path(self.dir, vp.PIN_FILENAME).write_bytes(b"junk")
        self.assertEqual(vp.voice_pin_state(self.dir), "corrupt")
        self.assertFalse(vp.check_voice_pin(self.dir, "2468"))
        vp.set_voice_pin(self.dir, "2468")
        self.assertEqual(vp.voice_pin_state(self.dir), "set")

    def test_stored_non_pin_shape_reads_corrupt(self):
        blob = secrets_store.protect_bytes(b"246824682468")
        pathlib.Path(self.dir, vp.PIN_FILENAME).write_bytes(blob)
        self.assertEqual(vp.voice_pin_state(self.dir), "corrupt")
        self.assertFalse(vp.check_voice_pin(self.dir, "246824682468"))

    def test_failed_clear_raises_instead_of_claiming_cleared(self):
        vp.set_voice_pin(self.dir, "2468")
        real_unlink = os.unlink

        def blocked(path, *args, **kwargs):
            if str(path).endswith(vp.PIN_FILENAME):
                raise PermissionError("locked")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(vp.os, "unlink", blocked):
            with self.assertRaises(OSError):
                vp.set_voice_pin(self.dir, "")
        self.assertTrue(vp.has_voice_pin(self.dir))

    def test_none_plaintext_envelope_current_behaviour_named(self):
        secrets_store.force_backend(secrets_store.BACKEND_NONE)
        try:
            vp.set_voice_pin(self.dir, "1357")
        finally:
            secrets_store.force_backend(None)
        raw = pathlib.Path(self.dir, vp.PIN_FILENAME).read_bytes()
        self.assertTrue(raw.startswith(b"VYUKENC1:none-plaintext:"))
        payload = raw.rsplit(b":", 1)[1]
        self.assertEqual(base64.b64decode(payload), b"1357")
        self.assertTrue(vp.check_voice_pin(self.dir, "1357"))


class OwnerPinUnificationTests(_Tmp):
    def test_one_owner_pin_across_surfaces(self):
        owner_root = pathlib.Path(self.dir, "profiles", "owner")
        vp.set_voice_pin(str(owner_root), "1111")
        vp.set_voice_pin(self.dir, "2222")
        self.assertEqual(vp.resolve_owner_pin_dir(self.dir),
                         str(owner_root))
        vp.set_owner_voice_pin(self.dir, "3333")
        self.assertEqual(vp.resolve_owner_pin_dir(self.dir),
                         str(owner_root))
        self.assertTrue(vp.check_voice_pin(str(owner_root), "3333"))
        self.assertFalse(vp.has_voice_pin(self.dir))
        vp.set_owner_voice_pin(self.dir, "")
        self.assertEqual(vp.voice_pin_state(str(owner_root)), "unset")
        self.assertEqual(vp.voice_pin_state(self.dir), "unset")

    def test_owner_pin_cannot_equal_guest_pin(self):
        guest_root = pathlib.Path(self.dir, "profiles", "guest")
        vp.set_voice_pin(str(guest_root), "2222")
        with self.assertRaises(ValueError):
            vp.set_owner_voice_pin(self.dir, "2222")
        self.assertEqual(vp.voice_pin_state(self.dir), "unset")


class ProfileSurfaceTests(_Tmp):
    def _enrol(self):
        vp.set_owner_voice_pin(self.dir, "1111")
        result = profiles.create_profile(
            self.dir, name="Priya", pin="2222", pin_confirm="2222",
            owner_pin="1111")
        self.assertTrue(result["ok"], result)
        return result

    def test_owner_pin_guesses_via_share_burn_the_shared_budget(self):
        self._enrol()
        for _ in range(3):
            result = profiles.grant_share(
                self.dir, "/tmp/photos", owner_pin="9999")
            self.assertFalse(result["ok"])
        result = profiles.grant_share(
            self.dir, "/tmp/photos", owner_pin="1111")
        self.assertFalse(result["ok"])
        events = profiles.list_audit_events(self.dir)
        kinds = [e["kind"] for e in events]
        self.assertEqual(kinds.count("share_refused"), 4)
        self.assertNotIn("9999", json.dumps(events))
        self.assertNotIn("1111", json.dumps(events))

    def test_voice_burned_budget_locks_switch_with_locked_words(self):
        self._enrol()
        owner_dir = vp.resolve_owner_pin_dir(self.dir)
        for guess in ("9000", "9001", "9002"):
            vp.check_voice_pin(owner_dir, guess)
        result = profiles.switch_profile(self.dir, "owner", "1111")
        self.assertFalse(result["ok"])
        self.assertIn("locked", result["reason"])

    def test_corrupt_lock_fields_neither_crash_nor_fail_open(self):
        self._enrol()
        registry_path = (pathlib.Path(self.dir) / "profiles"
                         / profiles.REGISTRY_FILENAME)
        registry = json.loads(registry_path.read_text())
        registry["profiles"]["guest"]["failed_attempts"] = "x"
        registry["profiles"]["guest"]["locked_until"] = "garbage"
        registry_path.write_text(json.dumps(registry))
        now = datetime.datetime.now()
        result = profiles.switch_profile(
            self.dir, "guest", "2222", now=now)
        self.assertFalse(result["ok"])
        self.assertIn("locked", result["reason"])
        later = now + datetime.timedelta(minutes=11)
        result = profiles.switch_profile(
            self.dir, "guest", "2222", now=later)
        self.assertTrue(result["ok"], result)

    def test_corrupt_attempt_count_correct_pin_recovers(self):
        self._enrol()
        registry_path = (pathlib.Path(self.dir) / "profiles"
                         / profiles.REGISTRY_FILENAME)
        registry = json.loads(registry_path.read_text())
        registry["profiles"]["guest"]["failed_attempts"] = "x"
        registry_path.write_text(json.dumps(registry))
        result = profiles.switch_profile(self.dir, "guest", "2222")
        self.assertTrue(result["ok"], result)
        registry = json.loads(registry_path.read_text())
        self.assertEqual(
            registry["profiles"]["guest"]["failed_attempts"], 0)


class VoiceLockTests(unittest.TestCase):
    def test_broken_threshold_never_verifies(self):
        for threshold in (-1.0, 0.0, float("nan"), float("inf"),
                          True, "high"):
            lock = VoiceLock(threshold=threshold)
            self.assertTrue(lock.enrol("owner", [1.0] + [0.0] * 15))
            result = lock.verify("owner", [0.0, 1.0] + [0.0] * 14)
            self.assertNotEqual(result["status"], "verified",
                                threshold)

    def test_non_finite_embedding_never_enrols(self):
        lock = VoiceLock()
        self.assertFalse(lock.enrol("owner", [float("nan")] + [0.0] * 15))
        self.assertFalse(lock.enrol("owner", [float("inf")] + [0.0] * 15))
        self.assertFalse(lock.enrol("owner", [True] + [False] * 15))
        self.assertFalse(lock.enrolled("owner"))


class GuiSurfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved = {k: v for k, v in sys.modules.items()
                      if k == "voice_assistant"
                      or k.startswith("voice_assistant.")}
        pkg = types.ModuleType("voice_assistant")
        pkg.__path__ = [str(ROOT)]
        core = types.ModuleType("voice_assistant.core")
        core.__path__ = [str(ROOT / "core")]
        gui = types.ModuleType("voice_assistant.gui")
        gui.__path__ = [str(ROOT / "gui")]
        sys.modules["voice_assistant"] = pkg
        sys.modules["voice_assistant.core"] = core
        sys.modules["voice_assistant.gui"] = gui
        try:
            from gui.window_session_learning import SessionLearningMixin
            from gui.window_session_typed import SessionTypedMixin
        except Exception as exc:
            raise unittest.SkipTest("GUI imports unavailable: %s" % exc)
        cls.learning = SessionLearningMixin
        cls.typed = SessionTypedMixin

    @classmethod
    def tearDownClass(cls):
        for key in [k for k in sys.modules
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")]:
            if key not in cls._saved:
                del sys.modules[key]
        for key, mod in cls._saved.items():
            sys.modules[key] = mod

    def test_spoken_pin_masked_in_history_bubble_and_learning(self):
        win = object.__new__(self.learning)
        win._transcript_history = []
        win._dictation_mode = False
        win._quoting_msg_id = None
        seen = {}
        win._consume_suppressed_echo = lambda text: False
        win._chat_dictation_stage = lambda text: False
        win._ack_is_self_sent = lambda text: False
        win._ack_receipt = lambda text, **kw: seen.setdefault(
            "ack", text)
        win._consume_typed_echo = lambda text: False
        win._add_bubble = lambda who, text, **kw: seen.setdefault(
            "bubble", text)
        win._maybe_confirm_reply = lambda text: seen.setdefault(
            "hook", text) or True
        win._learn_from_utterance = lambda text, **kw: seen.setdefault(
            "learn", text)
        win._on_transcript("user", "voice PIN 2468")
        self.assertEqual(seen["hook"], "voice PIN 2468")
        self.assertNotIn("2468", seen["bubble"])
        self.assertNotIn(
            "2468", win._transcript_history[0]["content"])
        self.assertNotIn("2468", seen.get("ack", ""))
        self.assertNotIn("learn", seen)

    def test_typed_pin_never_reaches_sent_history_or_brain_hooks(self):
        win = object.__new__(self.typed)
        cleared = []
        win.input_cmd = types.SimpleNamespace(
            text=lambda: "voice PIN 2468",
            clear=lambda: cleared.append(True))
        seen = {}
        win._maybe_confirm_reply = lambda text: seen.setdefault(
            "hook", text) or True
        win._send_typed_message()
        self.assertEqual(seen["hook"], "voice PIN 2468")
        self.assertEqual(cleared, [True])
        self.assertFalse(getattr(win, "_sent_history", []))


if __name__ == "__main__":
    unittest.main()
