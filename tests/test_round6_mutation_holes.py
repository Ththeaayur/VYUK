"""Round 6 mutation-testing hole closures.

Each test pins a behaviour that a deliberate single-point mutation
of the product code survived the pre-existing suite with: the
mutant is named in the test name suffix where it helps. These are
behaviour assertions on the documented contracts, not snapshots of
implementation detail, except the keystream vector, which pins the
on-disk envelope format so stored secrets stay readable.
"""

from __future__ import annotations

import base64
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path


class ConfirmGateHoleTests(unittest.TestCase):
    def setUp(self):
        from core import confirm_gate

        self.gate = confirm_gate
        with confirm_gate._pending_lock:
            self._saved_pending = dict(confirm_gate._pending)
            confirm_gate._pending.clear()
        self.addCleanup(self._restore)

    def _restore(self):
        with self.gate._pending_lock:
            self.gate._pending.clear()
            self.gate._pending.update(self._saved_pending)

    def _entry(self, expires_at):
        return {"tool_name": "send_email", "summary": "send",
                "expires_at": expires_at,
                "event": threading.Event(), "resolved": False,
                "approved": None, "error": None, "via": None,
                "folder": None}

    def test_two_live_pending_requests_are_ambiguous_c3(self):
        now = time.time()
        with self.gate._pending_lock:
            self.gate._pending[9101] = self._entry(now + 60)
            self.gate._pending[9102] = self._entry(now + 60)
        self.assertIsNone(self.gate.pending_request())

    def test_one_live_pending_request_is_returned_c3(self):
        now = time.time()
        with self.gate._pending_lock:
            self.gate._pending[9103] = self._entry(now + 60)
        pending = self.gate.pending_request()
        self.assertIsNotNone(pending)
        self.assertEqual(pending[0], 9103)

    def test_expired_pending_request_cannot_be_resolved_c4(self):
        entry = self._entry(time.time() - 1)
        with self.gate._pending_lock:
            self.gate._pending[9104] = entry
        self.assertFalse(self.gate.resolve_pending(9104, True))
        self.assertFalse(entry["resolved"])
        self.assertFalse(entry["event"].is_set())


class RiskLadderHoleTests(unittest.TestCase):
    def test_destination_priority_recipient_beats_cc_r6(self):
        from core.funnel.tool_classification import tier_destination

        self.assertEqual(
            tier_destination("send_email",
                             {"cc": "cc@example.com",
                              "to": "to@example.com"}),
            "to@example.com")
        self.assertEqual(
            tier_destination("send_email",
                             {"destination": "/tmp/out",
                              "url": "https://example.com"}),
            "https://example.com")

    def test_window_close_is_high_impact_tier_r8(self):
        from core.funnel.tools_gate_tier import _tool_tier

        self.assertEqual(
            _tool_tier("window_control", {"action": "close"}), 2)
        self.assertEqual(
            _tool_tier("window_control", {"action": "focus"}), 1)

    def test_click_anywhere_unknown_class_gates_r10(self):
        from core.funnel.tool_classification import tool_tier

        self.assertEqual(
            tool_tier("click_anywhere",
                      {"action_class": "unknown"})[0], "T2")
        self.assertEqual(tool_tier("click_anywhere", {})[0], "T2")
        self.assertEqual(
            tool_tier("click_anywhere",
                      {"action_class": "navigation"})[0], "T1")


class ProtectedPathHoleTests(unittest.TestCase):
    def test_env_variant_files_are_protected_pp2(self):
        from core.funnel.tools_gate_paths import _is_protected_path

        self.assertTrue(_is_protected_path("/home/u/proj/.env.local"))
        self.assertTrue(
            _is_protected_path("/home/u/proj/.env.production"))
        self.assertTrue(_is_protected_path("/home/u/proj/prod.env"))
        self.assertFalse(
            _is_protected_path("/home/u/proj/environment.txt"))

    def test_env_var_expansion_before_judging_pp6(self):
        from core.funnel.tools_gate_paths import _is_protected_path

        old = os.environ.get("VYUK_MUT_DIR")
        os.environ["VYUK_MUT_DIR"] = "/home/user/.ssh"
        try:
            self.assertTrue(
                _is_protected_path("$VYUK_MUT_DIR/notes.txt"))
            self.assertTrue(
                _is_protected_path("%VYUK_MUT_DIR%/notes.txt"))
        finally:
            if old is None:
                os.environ.pop("VYUK_MUT_DIR", None)
            else:
                os.environ["VYUK_MUT_DIR"] = old

    def test_file_control_copy_source_is_judged_pp7(self):
        from core.funnel.tools_gate_paths import (
            _protected_destination_hit)

        hit = _protected_destination_hit(
            "file_control",
            {"action": "copy", "path": "/home/u/.ssh/id_rsa",
             "destination": "/tmp/out.txt"})
        self.assertEqual(hit, "/home/u/.ssh/id_rsa")
        self.assertIsNone(_protected_destination_hit(
            "file_control",
            {"action": "copy", "path": "/home/u/notes.txt",
             "destination": "/tmp/out.txt"}))


class CaptureDenylistHoleTests(unittest.TestCase):
    def setUp(self):
        from core import capture_guard, config, confirm_gate

        self.guard = capture_guard
        self.config = config
        self.gate = confirm_gate
        self._saved_config = {}
        for name in ("capture_policy", "capture_denylist_processes",
                     "capture_denylist_title_keywords"):
            self._saved_config[name] = getattr(config, name, None)
            if hasattr(config, name):
                delattr(config, name)
        capture_guard.note_new_session()
        self.addCleanup(self._restore)

    def _restore(self):
        self.guard.clear_probe()
        self.guard.clear_windows_probe()
        self.guard.note_new_session()
        self.gate.clear_handler()
        for name, value in self._saved_config.items():
            if value is None:
                if hasattr(self.config, name):
                    delattr(self.config, name)
            else:
                setattr(self.config, name, value)

    def test_denylisted_process_is_blocked_cd1_cd8(self):
        self.assertIsNotNone(
            self.guard.window_capture_block("bitwarden.exe", "notes"))
        self.assertIsNotNone(self.guard.window_capture_block(
            "C:\\Program Files\\1Password\\1Password.exe", ""))
        self.assertIsNone(
            self.guard.window_capture_block("notepad.exe", "notes"))

    def test_denylist_title_keyword_is_substring_cd2(self):
        self.assertIsNotNone(self.guard.window_capture_block(
            "chrome.exe", "Sign in - Password Vault"))
        self.assertIsNone(self.guard.window_capture_block(
            "chrome.exe", "Quarterly report"))

    def test_configured_denylist_adds_never_replaces_cd3(self):
        self.config.capture_denylist_processes = ["myvaultapp"]
        self.assertIsNotNone(
            self.guard.window_capture_block("bitwarden", ""))
        self.assertIsNotNone(
            self.guard.window_capture_block("myvaultapp", ""))

    def test_denylist_refuses_even_when_pre_allowed_cd6(self):
        self.config.capture_policy = "pre-allowed"
        self.guard.set_probe(lambda: ("bitwarden.exe", "vault"))
        allowed, message = self.guard.ensure_capture_allowed(
            "system_audio")
        self.assertFalse(allowed)
        self.assertIn("denylist", message)

    def test_always_ask_remembers_nothing_cd7(self):
        self.config.capture_policy = "always-ask"
        self.guard.set_probe(lambda: ("notepad.exe", "notes"))
        asks = []

        def handler(name, summary):
            asks.append(name)
            return True

        self.gate.register_handler(handler)
        allowed, _message = self.guard.ensure_capture_allowed(
            "system_audio")
        self.assertTrue(allowed)
        self.assertFalse(
            self.guard.is_capture_approved("system_audio"))
        allowed, _message = self.guard.ensure_capture_allowed(
            "system_audio")
        self.assertTrue(allowed)
        self.assertEqual(len(asks), 2)


class SecretsEnvelopeHoleTests(unittest.TestCase):
    def test_truncated_blob_names_truncation_se2(self):
        from core import secrets_store

        blob = (b"VYUKENC1:machine-key:"
                + base64.b64encode(b"\x00" * 20))
        with self.assertRaises(ValueError) as ctx:
            secrets_store.unprotect_bytes(blob)
        self.assertIn("truncated", str(ctx.exception))

    def test_blob_without_envelope_refused_se3(self):
        from core import secrets_store

        blob = b"machine-key:" + base64.b64encode(b"\x00" * 60)
        with self.assertRaises(ValueError) as ctx:
            secrets_store.unprotect_bytes(blob)
        self.assertIn("no envelope", str(ctx.exception))

    def test_looks_protected_needs_prefix_at_start_se6(self):
        from core import secrets_store

        self.assertFalse(
            secrets_store.looks_protected(b"xxVYUKENC1:yy"))
        self.assertFalse(
            secrets_store.looks_protected("see VYUKENC1: inside"))
        self.assertTrue(
            secrets_store.looks_protected(b"VYUKENC1:machine-key:AA=="))

    def test_keystream_format_vector_se7(self):
        from core import secrets_store

        stream = secrets_store._keystream(
            bytes([1]) * 32, bytes([2]) * 16, 40)
        self.assertEqual(
            stream.hex(),
            "546fd8dc7ad3716e56176bd2941b927609921f40e0f5f68342663"
            "ee504716df9494c858511c352d0")


class UpdaterVerifyHoleTests(unittest.TestCase):
    def test_scalar_at_group_order_refused_u1(self):
        from core.health import updater_verify as uv

        identity = bytes([1]) + bytes(31)
        signature = identity + uv._ED_L.to_bytes(32, "little")
        self.assertFalse(
            uv._ed25519_verify(identity, b"manifest", signature))

    def test_overlong_signature_refused_u2(self):
        from core.health import updater_verify as uv

        identity = bytes([1]) + bytes(31)
        signature = identity + bytes(32)
        self.assertTrue(
            uv._ed25519_verify(identity, b"manifest", signature))
        self.assertFalse(uv._ed25519_verify(
            identity, b"manifest", signature + b"\x00"))

    def test_noncanonical_y_refused_u7(self):
        from core.health import updater_verify as uv

        with self.assertRaises(ValueError):
            uv._ed_decode_point(uv._ED_Q.to_bytes(32, "little"))


class ReachHoleTests(unittest.TestCase):
    def test_hex_literal_ip_judged_without_resolution_ss5(self):
        from core import reach

        refusal, _addresses = reach.url_target_refusal(
            "http://0x7f.0.0.1/", resolve=False)
        self.assertIsNotNone(refusal)

    def test_ipv4_mapped_metadata_refused_ss6(self):
        from core import reach

        refusal, _addresses = reach.url_target_refusal(
            "http://[::ffff:169.254.169.254]/", allow_private=True)
        self.assertIsNotNone(refusal)
        self.assertIn("metadata", refusal)

    def test_lan_range_is_slash_twelve_ss8(self):
        from core import reach

        self.assertTrue(reach.is_lan_target("172.16.0.5").ok)
        self.assertTrue(reach.is_lan_target("172.20.1.5").ok)
        self.assertTrue(reach.is_lan_target("172.31.255.1").ok)
        self.assertFalse(reach.is_lan_target("172.32.0.1").ok)

    def test_metadata_unresolved_only_tolerated_proxied_ss9(self):
        from core import reach

        class _DeadSocket:
            gaierror = OSError

            @staticmethod
            def getaddrinfo(*args, **kwargs):
                raise OSError("no such host")

        saved = reach.socket
        reach.socket = _DeadSocket
        try:
            self.assertIsNotNone(reach.metadata_url_refusal(
                "http://unresolvable.example/", proxied=False))
            self.assertIsNone(reach.metadata_url_refusal(
                "http://unresolvable.example/", proxied=True))
        finally:
            reach.socket = saved

    def test_pkce_verifier_minimum_length_ss10(self):
        from core import reach

        short = reach.validate_pkce_params(
            {"code_challenge_method": "S256",
             "code_verifier": "a" * 42})
        self.assertFalse(short.ok)
        exact = reach.validate_pkce_params(
            {"code_challenge_method": "S256",
             "code_verifier": "a" * 43})
        self.assertTrue(exact.ok)
        longest = reach.validate_pkce_params(
            {"code_challenge_method": "S256",
             "code_verifier": "a" * 128})
        self.assertTrue(longest.ok)
        over = reach.validate_pkce_params(
            {"code_challenge_method": "S256",
             "code_verifier": "a" * 129})
        self.assertFalse(over.ok)


class DiskIndexHoleTests(unittest.TestCase):
    def setUp(self):
        from core import disk_index

        self.disk_index = disk_index
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.root = self.dir / "docs"
        self.root.mkdir()
        old_data = disk_index.DATA_DIR
        disk_index.DATA_DIR = self.dir / "data"
        disk_index.DATA_DIR.mkdir()
        self.addCleanup(setattr, disk_index, "DATA_DIR", old_data)
        old_env = os.environ.get("VYUK_KNOWLEDGE_DIR")
        os.environ["VYUK_KNOWLEDGE_DIR"] = str(self.dir / "knowledge")
        self.addCleanup(self._restore_env, old_env)
        if not disk_index.fts5_available():
            self.skipTest("SQLite FTS5 is unavailable")

    def _restore_env(self, old_env):
        if old_env is None:
            os.environ.pop("VYUK_KNOWLEDGE_DIR", None)
        else:
            os.environ["VYUK_KNOWLEDGE_DIR"] = old_env

    def test_protected_folder_contents_never_indexed_d1(self):
        vault = self.root / "credentials_backup"
        vault.mkdir()
        (vault / "notes.txt").write_text(
            "vaultsecretmarker inside\n", encoding="utf-8")
        (self.root / "plain.txt").write_text(
            "plainmarker outside\n", encoding="utf-8")
        self.disk_index.index_files(folders=str(self.root))
        found = self.disk_index.search_indexed_files(
            "vaultsecretmarker")
        self.assertNotIn("vaultsecretmarker inside", found)
        self.assertNotIn("credentials_backup", found)
        plain = self.disk_index.search_indexed_files("plainmarker")
        self.assertIn("plain.txt", plain)

    def test_symlinked_file_content_never_indexed_d4(self):
        outside = self.dir / "outside.txt"
        outside.write_text("linksecretmarker outside\n",
                           encoding="utf-8")
        link = self.root / "linked.txt"
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest("symlinks unavailable")
        (self.root / "plain.txt").write_text(
            "plainmarker inside\n", encoding="utf-8")
        self.disk_index.index_files(folders=str(self.root))
        found = self.disk_index.search_indexed_files(
            "linksecretmarker")
        self.assertNotIn("linksecretmarker outside", found)
        self.assertNotIn("linked.txt", found)

    def test_search_limit_is_exact_d5(self):
        for index in range(3):
            (self.root / f"doc{index}.txt").write_text(
                "sharedmarker document\n", encoding="utf-8")
        self.disk_index.index_files(folders=str(self.root))
        found = self.disk_index.search_indexed_files(
            "sharedmarker", limit=2)
        result_lines = [line for line in found.splitlines()
                        if ".txt" in line]
        self.assertEqual(len(result_lines), 2)


if __name__ == "__main__":
    unittest.main()
