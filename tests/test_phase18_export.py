# Phase 18 §5e — "your data is a folder": export/import by voice.
#
# The seams (core/backup.py: export_my_data / import_my_data) and
# the my_data registry tool. The bundle is the encrypted backup
# (VYUKBK1, passphrase-required); the tests prove the D-EXP-2..4
# promises: no secret ever enters a bundle, a corrupt bundle
# refuses and touches nothing, the pre-restore folder is kept.
import io
import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import types as _types
import unittest
import zipfile
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# The `voice_assistant` package is synthesised, not on disk (the
# test_ui_p2 shape): the GUI modules import through it, so the
# Settings-seam tests below alias the packages here. Re-ensure
# at use time, not only at import: a co-run suite can tear the
# aliases down between tests — test_chat_ui's WindowBase
# _teardown_shim pops voice_assistant + voice_assistant.core
# (and the gui alias) while the cached gui.* modules still
# reference them — so a later suite that imports a GUI module
# through the facade fails with ModuleNotFoundError unless the
# aliases are back. The helper is idempotent: a co-run suite
# may already have its own aliases, and those are left alone.
def _ensure_voice_assistant_packages():
    for _name, _path in (
            ("voice_assistant", str(_ROOT)),
            ("voice_assistant.core", str(_ROOT / "core")),
            ("voice_assistant.gui", str(_ROOT / "gui"))):
        if _name not in sys.modules:
            _pkg = _types.ModuleType(_name)
            _pkg.__path__ = [_path]
            sys.modules[_name] = _pkg


_ensure_voice_assistant_packages()

from core import backup as _backup
from core.funnel.tool_classification import (
    _CONFIRM_GATE_TOOLS, tool_tier_static)

PASS = "test-backup-passphrase"
SENTINEL_TOKEN = "SENTINEL-TOKEN-7f3a9-do-not-collect"


def _make_data_dir(root):
    """A small live data dir: memories, milestones, assistant.db,
    plus a planted secret store (a fake google_token.json) that
    must NEVER enter a bundle."""
    data = os.path.join(root, "data")
    os.makedirs(os.path.join(data, "memories"), exist_ok=True)
    with open(os.path.join(data, "memories", "note1.md"), "w",
              encoding="utf-8") as fh:
        fh.write("# a memory\nthe owner likes tea\n")
    with open(os.path.join(data, "memories", "note2.md"), "w",
              encoding="utf-8") as fh:
        fh.write("# another\nsecond memory file\n")
    with open(os.path.join(data, "milestones.jsonl"), "w",
              encoding="utf-8") as fh:
        fh.write('{"event": "first-run", "at": "2026-12-05"}\n')
    db_path = os.path.join(data, "assistant.db")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        conn.execute("INSERT INTO notes (body) VALUES (?)",
                     ("assistant db row",))
        conn.commit()
    finally:
        conn.close()
    # Planted secret store (D-EXP-2): the token file lives in
    # data/ in production too — the export must not collect it.
    with open(os.path.join(data, "google_token.json"), "w",
              encoding="utf-8") as fh:
        fh.write(json.dumps({"token": SENTINEL_TOKEN}))
    _backup.set_backup_passphrase(data, PASS)
    return data


def _decrypt_entries(bundle_path, passphrase=PASS):
    """(names, {name: bytes}) — the decrypted bundle contents."""
    inner, error = _backup._read_bundle_zip(bundle_path, passphrase)
    assert error is None, error
    out = {}
    with zipfile.ZipFile(io.BytesIO(inner), "r") as zf:
        for name in zf.namelist():
            out[name] = zf.read(name)
    return sorted(out), out


class _ExportBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = _make_data_dir(self.tmp.name)
        # The import seam applies config-backed settings through
        # save_env_setting — record them, never write the real .env.
        self.saved = []
        self._save_patch = mock.patch(
            "core.config.save_env_setting",
            side_effect=lambda k, v, **kw: self.saved.append((k, v)))
        self._save_patch.start()
        self.addCleanup(self._save_patch.stop)

    def _export(self, **kw):
        return _backup.export_my_data(data_dir=self.data, **kw)


class ExportSeamTests(_ExportBase):
    def test_export_writes_manual_bundle_that_verifies(self):
        rep = self._export()
        bundle = rep["bundle"]
        self.assertTrue(os.path.isfile(bundle))
        self.assertIn("vyuk-export-", os.path.basename(bundle))
        check = _backup.verify_bundle(bundle, passphrase=PASS)
        self.assertTrue(check["ok"], check)
        self.assertEqual(check["manifest"]["backup_kind"], "manual")
        self.assertIn("Exported your data", rep["sentence"])
        self.assertIn("sign in again", rep["sentence"])

    def test_export_to_named_destination(self):
        dest = os.path.join(self.tmp.name, "mine.vyukbak")
        rep = self._export(destination=dest)
        self.assertEqual(rep["bundle"], dest)
        self.assertTrue(os.path.isfile(dest))

    def test_export_without_passphrase_refuses_and_writes_nothing(self):
        os.unlink(os.path.join(
            self.data, _backup.PASSPHRASE_FILENAME))
        with self.assertRaises(ValueError) as ctx:
            self._export()
        self.assertIn("no backup passphrase", str(ctx.exception))
        self.assertEqual(
            os.listdir(os.path.join(self.data, "backups")) if
            os.path.isdir(os.path.join(self.data, "backups")) else [],
            [])

    def test_export_self_verify_failure_deletes_bundle(self):
        with mock.patch.object(
                _backup, "verify_bundle",
                return_value={"ok": False,
                              "failed": ["tampered: hash mismatch"]}):
            with self.assertRaises(ValueError) as ctx:
                self._export()
        self.assertIn("did not verify", str(ctx.exception))
        self.assertEqual(
            [f for f in os.listdir(os.path.join(self.data, "backups"))
             if f.endswith(".vyukbak")], [])


class SecretsExclusionTests(_ExportBase):
    """D-EXP-2: the bundle holds settings, memories, milestones
    and the assistant DB — never a secret store, never a key."""

    def test_no_secret_store_or_key_enters_the_bundle(self):
        rep = self._export()
        names, entries = _decrypt_entries(rep["bundle"])
        for secret in ("google_token.json", "gemini_token.json",
                       ".env", ".vyuk_secret_key"):
            self.assertNotIn(secret, names, secret)
        for name, blob in entries.items():
            self.assertNotIn(SENTINEL_TOKEN.encode("utf-8"), blob,
                             name)
            # No envelope-shaped secret anywhere in the bundle.
            self.assertNotIn(b"VYUKBK1", blob, name)

    def test_bundle_holds_the_live_state(self):
        rep = self._export()
        names, entries = _decrypt_entries(rep["bundle"])
        self.assertIn("settings.json", names)
        self.assertIn("memories/note1.md", names)
        self.assertIn("memories/note2.md", names)
        self.assertIn("milestones.jsonl", names)
        self.assertIn("assistant.db", names)
        self.assertIn(b"assistant db row", entries["assistant.db"])


class ImportSeamTests(_ExportBase):
    def _wipe_live_state(self):
        import shutil
        shutil.rmtree(os.path.join(self.data, "memories"))
        os.unlink(os.path.join(self.data, "milestones.jsonl"))
        os.unlink(os.path.join(self.data, "assistant.db"))

    def test_round_trip_restores_live_state_and_keeps_snapshot(self):
        rep = self._export()
        # Change the live state AFTER the export: the snapshot must
        # keep the pre-restore state, not the exported one.
        with open(os.path.join(self.data, "memories", "note1.md"),
                  "w", encoding="utf-8") as fh:
            fh.write("# changed after export\n")
        os.unlink(os.path.join(self.data, "assistant.db"))
        out = _backup.import_my_data(data_dir=self.data)
        self.assertEqual(out["bundle"], rep["bundle"])
        with open(os.path.join(self.data, "memories", "note1.md"),
                  encoding="utf-8") as fh:
            self.assertIn("the owner likes tea", fh.read())
        self.assertTrue(os.path.isfile(
            os.path.join(self.data, "assistant.db")))
        conn = sqlite3.connect(
            os.path.join(self.data, "assistant.db"))
        try:
            rows = conn.execute("SELECT body FROM notes").fetchall()
        finally:
            conn.close()
        self.assertEqual(rows, [("assistant db row",)])
        # The pre-restore folder is kept as a dated backup.
        snap = out["snapshot"]
        self.assertIsNotNone(snap)
        self.assertTrue(os.path.isdir(snap))
        with open(os.path.join(snap, "memories", "note1.md"),
                  encoding="utf-8") as fh:
            self.assertIn("changed after export", fh.read())
        self.assertIn("previous data is kept", out["sentence"])
        self.assertIn("never in the bundle", out["sentence"])

    def test_corrupt_bundle_refuses_and_touches_nothing(self):
        rep = self._export()
        with open(rep["bundle"], "r+b") as fh:
            fh.seek(20)
            fh.write(b"\x00\x00\x00\x00")
        before = sorted(os.listdir(self.data))
        with self.assertRaises(ValueError) as ctx:
            _backup.import_my_data(data_dir=self.data)
        self.assertIn("failed verification", str(ctx.exception))
        self.assertEqual(sorted(os.listdir(self.data)), before)
        # No snapshot was taken for a bundle that never verified.
        self.assertEqual(
            [e for e in os.listdir(self.tmp.name)
             if e.startswith(_backup.SNAPSHOT_PREFIX)], [])

    def test_wrong_passphrase_refuses(self):
        self._export()
        _backup.set_backup_passphrase(self.data, "another-passphrase")
        with self.assertRaises(ValueError) as ctx:
            _backup.import_my_data(data_dir=self.data)
        self.assertIn("failed verification", str(ctx.exception))

    def test_missing_bundle_refuses(self):
        with self.assertRaises(ValueError) as ctx:
            _backup.import_my_data("/nonexistent/bundle.vyukbak",
                                   data_dir=self.data)
        self.assertIn("no bundle", str(ctx.exception))

    def test_no_bundle_found_refuses(self):
        with self.assertRaises(ValueError) as ctx:
            _backup.import_my_data(data_dir=self.data)
        self.assertIn("no export found", str(ctx.exception))

    def test_missing_passphrase_refuses(self):
        self._export()
        os.unlink(os.path.join(
            self.data, _backup.PASSPHRASE_FILENAME))
        with self.assertRaises(ValueError) as ctx:
            _backup.import_my_data(data_dir=self.data)
        self.assertIn("no backup passphrase", str(ctx.exception))

    def test_qsettings_keys_skipped_and_named_without_a_setter(self):
        # The bundle carries display prefs (the GUI export's
        # qsettings_get); a voice import has no QSettings writer,
        # so they land in settings_skipped and the sentence names
        # them instead of silently dropping them.
        rep = self._export(qsettings_get=lambda k, d=None: (
            "dark" if k == "theme" else None))
        self._wipe_live_state()
        out = _backup.import_my_data(data_dir=self.data,
                                     qsettings_set=None)
        self.assertIn("theme", out["settings_skipped"])
        self.assertIn("theme", out["sentence"])

    def test_snapshot_excludes_backups_and_prunes_to_three(self):
        self._export()
        for _ in range(5):
            _backup.snapshot_data_dir(self.data)
        snaps = sorted(
            e for e in os.listdir(self.tmp.name)
            if e.startswith(_backup.SNAPSHOT_PREFIX))
        self.assertEqual(len(snaps), 3)
        for snap in snaps:
            self.assertNotIn(
                "backups",
                os.listdir(os.path.join(self.tmp.name, snap)))

    def test_verify_accepts_the_portability_format_too(self):
        # The GUI's old export format ("vyuk-portability-1") is
        # the same encrypted envelope — one bundle path means it
        # verifies here instead of stranding the user's export.
        from core import portability as _port
        settings = {"voice_name": "test"}
        path = os.path.join(self.tmp.name, "port.vyukbak")
        _port.export_bundle(self.data, settings, path,
                            passphrase=PASS)
        check = _backup.verify_bundle(path, passphrase=PASS)
        self.assertTrue(check["ok"], check)


class VoiceToolTests(_ExportBase):
    def setUp(self):
        super().setUp()
        # The §3 risk-test gate setup: taint cleared, no shell
        # foreground, no speaker lock, session proven as the user.
        from core import injection
        from core import config as _app_config
        from core.funnel import tool_classification as _tc
        from core.funnel import tools_gate as _gate
        injection.clear_taint(force=True)
        _tc._foreground_is_shell = lambda: False
        _app_config.speaker_lock = False
        _gate.set_session_provenance("user")
        # The confirm gate answers through its registered handler
        # (the §3 JournalCompensationTests pattern), and receipts
        # go to a temp store, never the real data dir. The
        # SINGLETON registry is the one that carries all packs
        # (a fresh ToolRegistry() holds only the 7 default tools).
        from core import confirm_gate
        from core import tool_receipts as receipts
        from core.funnel import tool_operations as ops
        self._confirm_gate = confirm_gate
        confirm_gate.clear_handler()
        confirm_gate.register_handler(lambda *a, **k: True)
        self._tmp_receipts = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_receipts.cleanup)
        receipts.install_store(
            pathlib.Path(self._tmp_receipts.name) / "receipts.jsonl")
        receipts.reset_receipt_degraded()
        ops.set_store({})
        from core.funnel.tools_registry import tools as _singleton
        self._reg = _singleton

    def tearDown(self):
        self._confirm_gate.clear_handler()
        from core import tool_receipts as receipts
        receipts.reset_default()
        super().tearDown()

    def test_my_data_is_declared_t2_and_confirm_gated(self):
        decls = self._reg.get_declarations()
        mine = [d for d in decls if d["name"] == "my_data"]
        self.assertEqual(len(mine), 1)
        self.assertEqual(
            sorted(mine[0]["parameters"]["properties"]),
            ["action", "bundle_path", "destination"])
        self.assertIs(
            mine[0]["parameters"]["additionalProperties"], False)
        self.assertEqual(tool_tier_static("my_data")[0], "T2")
        self.assertIn("my_data", _CONFIRM_GATE_TOOLS)

    def test_voice_export_through_the_registry(self):
        # The handler reads the live DATA_DIR; point it at the
        # fixture for the duration of the call.
        import core.config as _cfg
        with mock.patch.object(_cfg, "DATA_DIR", self.data):
            result = self._reg.execute("my_data",
                                       {"action": "export"})
        self.assertIn("Exported your data", str(result))

    def test_unknown_action_is_a_plain_refusal(self):
        import core.config as _cfg
        with mock.patch.object(_cfg, "DATA_DIR", self.data):
            result = self._reg.execute("my_data",
                                       {"action": "explode"})
        self.assertIn("export or import", str(result))


class GuiSeamTests(_ExportBase):
    """The Settings buttons call the same seams as the voice
    tool — the GUI export must include assistant.db (the old
    portability export lost it)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The GUI import below goes through the synthesised
        # voice_assistant aliases — re-ensure them here, because
        # a co-run suite (test_chat_ui's WindowBase) tears them
        # down in its teardown while the gui.* modules persist.
        _ensure_voice_assistant_packages()

    def _stub(self):
        from gui.window_settings_privacy import SettingsPrivacyMixin
        stub = unittest.mock.Mock(spec=SettingsPrivacyMixin)
        label = unittest.mock.Mock()
        label.texts = []
        label.setText = lambda t: label.texts.append(t)
        stub._w10_port_status = label
        stub.settings = {}
        stub._apply_saved_settings = lambda: None
        return stub

    def _patch_data_dir(self):
        """Patch DATA_DIR on BOTH copies of core.config: the GUI
        reads it through voice_assistant.core.gui_facade (the
        dual-copy module), the seams through top-level core.config
        (the §5d Doctor-test pattern)."""
        import contextlib
        import core.config as _cfg
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(
            _cfg, "DATA_DIR", self.data))
        _va_config = sys.modules.get("voice_assistant.core.config")
        if _va_config is not None:
            stack.enter_context(mock.patch.object(
                _va_config, "DATA_DIR", self.data))
        return stack

    def test_gui_export_includes_assistant_db(self):
        from gui.window_settings_privacy import SettingsPrivacyMixin
        stub = self._stub()
        dest = os.path.join(self.tmp.name, "gui.vyukbak")
        with self._patch_data_dir(), \
            mock.patch(
                "PySide6.QtWidgets.QFileDialog.getSaveFileName",
                return_value=(dest, "")), \
            mock.patch(
                "gui.window_settings_privacy.qsettings_contains",
                side_effect=lambda k, settings=None: k in settings), \
            mock.patch(
                "gui.window_settings_privacy.qsettings_get",
                side_effect=lambda k, settings=None: settings.get(k)):
            SettingsPrivacyMixin._w10_export_data(stub)
        self.assertTrue(os.path.isfile(dest))
        names, _entries = _decrypt_entries(dest)
        self.assertIn("assistant.db", names)
        self.assertTrue(any("Exported" in t
                            for t in stub._w10_port_status.texts))

    def test_gui_import_restores_and_names_snapshot(self):
        from gui.window_settings_privacy import SettingsPrivacyMixin
        rep = self._export()
        stub = self._stub()
        with self._patch_data_dir(), \
            mock.patch(
                "PySide6.QtWidgets.QFileDialog.getOpenFileName",
                return_value=(rep["bundle"], "")), \
            mock.patch(
                "gui.window_settings_privacy.qsettings_set",
                side_effect=lambda k, v, settings=None: (
                    settings.__setitem__(k, v))):
            SettingsPrivacyMixin._w10_import_data(stub)
        self.assertTrue(any("Imported" in t
                            for t in stub._w10_port_status.texts))
        self.assertTrue(any("previous data kept at" in t
                            for t in stub._w10_port_status.texts))
        self.assertTrue(os.path.isfile(
            os.path.join(self.data, "assistant.db")))


if __name__ == "__main__":
    unittest.main()
