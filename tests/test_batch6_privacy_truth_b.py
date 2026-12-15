"""Batch 6 proofs for audit findings F-41 and F-42, plus the
Batch 5 leftover first-expiry sentence.

F-41: BYOK cloud turns carry a truthful ledger destination
(byok:<provider>, which the sentence table already knows)
instead of rendering as unlabelled egress; the cloud per-turn
memory refresh selects pinned plus matching facts instead of
filling the budget with unrelated recent ones, and the copy
says what is actually sent; the Doctor egress table covers
the BYOK modes and carries the network-tool caveat, and its
local row no longer claims nothing leaves.

F-42: disconnect clears the in-memory token-derived caches
(the signed-in-email cache no longer holds the refresh token
itself, and is cleared whole); a full-screen capture checks
every visible window across monitors against the denylist
and fails closed when neither the foreground nor the window
list can be read; the Permissions page states plainly which
senses start on and which start off, defaults unchanged.

Expiry: the Testing sentence rides the three expiry sites,
gated on the one release-state source in core, and the
persisted marker makes the token site show it once per
sign-in cycle.
"""

import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class ByokLedgerLabelTests(unittest.TestCase):
    def test_every_provider_destination_is_labelled(self):
        from core import privacy_copy as pc
        from core.provider_identity import (
            TEXT_PROVIDER_TABLE, ledger_destination)

        for pid in TEXT_PROVIDER_TABLE:
            dest = ledger_destination(pid)
            self.assertTrue(
                pc.is_known_egress_destination(dest),
                f"{pid} -> {dest} is unlabelled")
            sentence = pc.ledger_sentence(
                dest, "words+memory-context")
            self.assertNotIn("unlabelled", sentence)
        self.assertEqual(ledger_destination("groq"), "groq-cloud")
        self.assertEqual(
            ledger_destination("gemini"), "gemini-cloud")
        self.assertEqual(
            ledger_destination("openai"), "byok:openai")
        self.assertIn(
            "your openai key's provider",
            pc.ledger_sentence("byok:openai", "screenshot"))

    def test_cloud_callers_use_the_labelled_destination(self):
        for rel in ("core/voice/cloud_text_turn.py",
                    "core/voice/cloud_text_goal.py"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("ledger_destination(provider)", text)
            self.assertNotIn('f"{provider}-cloud"', text)


class MemoryContextRelevanceTests(unittest.TestCase):
    def _store(self, td):
        from core.memory.memory import MemoryStore

        store = MemoryStore(db_path=os.path.join(td, "m.db"))
        store.save_fact("identity", "user_name", "Probe Person")
        store.save_fact("general", "dog_name", "Biscuit the dog")
        store.save_fact("general", "car_model", "Zebra hatchback")
        store.save_fact("general", "holiday_city", "Lisbon")
        return store

    def test_relevant_only_drops_unrelated_facts(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {
                    "VYUK_MEMORIES_DIR": os.path.join(td, "mem")}):
                store = self._store(td)
                block = store.get_memory_context_prompt(
                    utterance="what is my dog called",
                    relevant_only=True)
        self.assertIn("Biscuit", block)
        self.assertIn("Probe Person", block)
        self.assertNotIn("Zebra hatchback", block)
        self.assertNotIn("Lisbon", block)
        self.assertIn("not shown here", block)

    def test_default_block_keeps_everything(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {
                    "VYUK_MEMORIES_DIR": os.path.join(td, "mem")}):
                store = self._store(td)
                block = store.get_memory_context_prompt(
                    utterance="what is my dog called")
        self.assertIn("Zebra hatchback", block)
        self.assertIn("Lisbon", block)

    def test_copy_says_what_is_sent(self):
        from core import privacy_copy as pc

        self.assertNotIn("facts she needs", pc.PRIVACY_PROMISE)
        self.assertIn("pinned and recent", pc.PRIVACY_PROMISE)
        label = pc.EGRESS_WHAT_LABELS["words+memory-context"]
        self.assertNotIn("needed to answer", label)
        self.assertIn("pinned, recent, and matching", label)
        self.assertNotIn(
            "needed to answer", pc.GEMINI_PRIVACY_ROW["what"])


class DoctorEgressTableTests(unittest.TestCase):
    def test_table_covers_byok_and_network_tools(self):
        import doctor as doctor_mod
        from core.provider_identity import TEXT_PROVIDER_TABLE

        lines = doctor_mod.data_egress_lines()
        modes = " ".join(mode for mode, _s in lines)
        text = " ".join(sentence for _m, sentence in lines)
        for pid, row in TEXT_PROVIDER_TABLE.items():
            if pid == "groq":
                continue
            self.assertIn(row["display"], modes)
        self.assertIn("network tools", modes)
        self.assertIn("local included", text)
        self.assertNotIn("nothing leaves the machine", text)
        local = [s for m, s in lines if m.startswith("local")][0]
        self.assertIn("no words go to a cloud brain", local)


class DisconnectCacheTests(unittest.TestCase):
    def test_disconnect_leaves_no_token_trace_in_caches(self):
        from core import audit, gemini_oauth
        from core import google_services_token as token

        secret = "probe-refresh-token-value-4711"
        gemini_oauth._EMAIL_CACHE["refresh_fingerprint"] = "fp"
        gemini_oauth._EMAIL_CACHE["email"] = "probe@example.com"
        token._LIVE_PROBE_CACHE["gemini_token.json"] = (
            "fingerprint", True, 0.0)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(
                    token, "_token_path",
                    return_value=pathlib.Path(tmp) / "gemini_token.json"), \
                mock.patch.object(
                    audit, "scan_logs_for_secrets",
                    return_value={"hits": []}), \
                mock.patch.object(
                token, "_keyring_token_read", return_value=None), \
                mock.patch.object(
                    token, "_read_token_file_text",
                    return_value=None), \
                mock.patch.object(
                    token, "_keyring_token_delete",
                    return_value=(True, "")), \
                mock.patch.object(
                    token, "_delete_token_file", return_value=True):
            sentence = token.disconnect("gemini_token.json")
        self.assertIn("no trace", sentence)
        self.assertEqual(gemini_oauth._EMAIL_CACHE, {})
        self.assertNotIn(
            "gemini_token.json", token._LIVE_PROBE_CACHE)
        self.assertNotIn(secret, repr(gemini_oauth._EMAIL_CACHE))

    def test_email_cache_never_holds_the_token_itself(self):
        text = (ROOT / "core" / "gemini_oauth.py").read_text(
            encoding="utf-8")
        self.assertNotIn('_EMAIL_CACHE["refresh_token"]', text)
        self.assertIn("refresh_fingerprint", text)
        self.assertIn("def clear_email_cache", text)


class CaptureDenylistTests(unittest.TestCase):
    def setUp(self):
        from core import capture_guard

        self.guard = capture_guard
        self.addCleanup(capture_guard.clear_probe)
        self.addCleanup(capture_guard.clear_windows_probe)

    def test_denylisted_window_on_second_monitor_blocks(self):
        self.guard.set_probe(lambda: ("notepad.exe", "notes"))
        self.guard.set_windows_probe(lambda: [
            ("notepad.exe", "notes"),
            ("1password.exe", "1Password"),
        ])
        blocked = self.guard.foreground_capture_block(
            full_screen=True)
        self.assertIsNotNone(blocked)
        self.assertIn("denylist", blocked)
        self.assertIsNone(self.guard.foreground_capture_block())

    def test_unknown_foreground_full_screen_fails_closed(self):
        self.guard.set_probe(lambda: (None, None))
        self.guard.set_windows_probe(lambda: None)
        blocked = self.guard.foreground_capture_block(
            full_screen=True)
        self.assertIsNotNone(blocked)
        self.assertIn("could not tell which windows", blocked)
        self.assertIsNone(self.guard.foreground_capture_block())

    def test_enumeration_proves_clean_full_screen(self):
        self.guard.set_probe(lambda: (None, None))
        self.guard.set_windows_probe(lambda: [
            ("notepad.exe", "notes"),
            ("chrome.exe", "Example page"),
        ])
        self.assertIsNone(
            self.guard.foreground_capture_block(full_screen=True))


    def test_denylisted_window_on_captured_monitor_blocks(self):
        self.guard.set_probe(lambda: ("notepad.exe", "notes"))
        self.guard.set_windows_probe(lambda: [
            ("notepad.exe", "notes", (0, 0, 800, 600)),
            ("1password.exe", "1Password", (100, 100, 900, 700)),
        ])
        blocked = self.guard.foreground_capture_block(
            bbox=(0, 0, 1920, 1080))
        self.assertIsNotNone(blocked)
        self.assertIn("this capture would include it", blocked)

    def test_denylisted_window_off_captured_monitor_passes(self):
        self.guard.set_probe(lambda: ("notepad.exe", "notes"))
        self.guard.set_windows_probe(lambda: [
            ("notepad.exe", "notes", (0, 0, 800, 600)),
            ("1password.exe", "1Password", (2000, 0, 2800, 700)),
        ])
        self.assertIsNone(self.guard.foreground_capture_block(
            bbox=(0, 0, 1920, 1080)))

    def test_unknown_windows_bbox_capture_fails_closed(self):
        self.guard.set_probe(lambda: (None, None))
        self.guard.set_windows_probe(lambda: None)
        blocked = self.guard.foreground_capture_block(
            bbox=(0, 0, 1920, 1080))
        self.assertIsNotNone(blocked)
        self.assertIn("could not tell which windows", blocked)


class PermissionsSurfacingTests(unittest.TestCase):
    def test_defaults_summary_names_both_postures(self):
        from gui.pf_permissions import defaults_summary

        summary = defaults_summary()
        self.assertIn("Microphone and Camera start OFF", summary)
        self.assertIn("Screen, Files, Browser control", summary)
        self.assertIn("start ON", summary)

    def test_unknown_state_line_is_truthful_per_sense(self):
        from gui.pf_permissions import (
            PERMISSION_UNKNOWN, PermissionEntry)

        def entry(pid):
            return PermissionEntry(
                pid, pid, "used", PERMISSION_UNKNOWN)

        self.assertIn("off until", entry("microphone").state_line())
        self.assertIn("off until", entry("camera").state_line())
        for pid in ("screen", "files", "browser"):
            self.assertIn(
                "on by default", entry(pid).state_line(), pid)
        self.assertIn(
            "Starts on", entry("screen").default_line())
        self.assertIn(
            "Starts off", entry("camera").default_line())

    def test_defaults_themselves_unchanged(self):
        from core import permission_grants as pg

        self.assertEqual(
            pg.FAIL_CLOSED_IDS,
            frozenset({"microphone", "camera"}))


class TestingExpiryTests(unittest.TestCase):
    def test_sentence_gated_on_release_state(self):
        from core import google_release as gr

        self.assertIn("every 7 days", gr.TESTING_EXPIRY_SENTENCE)
        gr.TESTING_EXPIRY_SENTENCE.encode("ascii")
        self.assertEqual(
            gr.testing_expiry_sentence("testing"),
            gr.TESTING_EXPIRY_SENTENCE)
        self.assertEqual(gr.testing_expiry_sentence("published"), "")
        self.assertEqual(gr.testing_expiry_sentence("closed"), "")
        with mock.patch.dict(os.environ, {
                "VYUK_GOOGLE_RELEASE_STATE": "published"}):
            self.assertEqual(gr.google_release_state(), "published")
            self.assertEqual(gr.testing_expiry_sentence(), "")

    def test_one_source_of_truth_for_onboarding(self):
        from core import google_release as gr

        text = (ROOT / "gui" / "onboarding_pages.py").read_text(
            encoding="utf-8")
        self.assertIn("google_release", text)
        self.assertNotIn('GOOGLE_RELEASE_STATE = "testing"', text)
        self.assertEqual(gr.GOOGLE_RELEASE_STATE, "testing")

    def test_marker_shows_sentence_once_per_signin(self):
        from core import google_release as gr

        with tempfile.TemporaryDirectory() as td:
            marker = pathlib.Path(td) / "marker.json"
            with mock.patch.object(
                    gr, "_marker_path", return_value=marker):
                gr.note_signin()
                self.assertEqual(
                    gr.first_expiry_sentence(),
                    gr.TESTING_EXPIRY_SENTENCE)
                self.assertEqual(gr.first_expiry_sentence(), "")
                gr.note_signin()
                self.assertEqual(
                    gr.first_expiry_sentence(),
                    gr.TESTING_EXPIRY_SENTENCE)
                self.assertEqual(
                    gr.first_expiry_sentence("published"), "")

    def test_brain_facing_refusal_carries_sentence_in_testing(self):
        from core import gemini_oauth

        with mock.patch.dict(os.environ, {
                "VYUK_GOOGLE_RELEASE_STATE": "testing"}):
            refusal = gemini_oauth.sign_in_expired_refusal()
        self.assertIn("every 7 days", refusal)
        self.assertIn("signing in again is expected", refusal)
        with mock.patch.dict(os.environ, {
                "VYUK_GOOGLE_RELEASE_STATE": "published"}):
            refusal = gemini_oauth.sign_in_expired_refusal()
        self.assertNotIn("every 7 days", refusal)


if __name__ == "__main__":
    unittest.main()
