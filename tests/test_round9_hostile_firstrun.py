import errno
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
try:
    import sounddevice  # noqa: F401
except Exception:
    sys.modules.setdefault("sounddevice", types.ModuleType("sounddevice"))

try:
    from PySide6.QtWidgets import (
        QApplication, QComboBox, QLabel, QProgressBar, QPushButton)
    _QT = True
except Exception:
    _QT = False

_APP = None


def setUpModule():
    global _APP
    if not _QT:
        return
    if QApplication.instance() is None:
        _APP = QApplication(sys.argv)
    pkg = types.ModuleType("voice_assistant")
    pkg.__path__ = [str(ROOT)]
    core = types.ModuleType("voice_assistant.core")
    core.__path__ = [str(ROOT / "core")]
    sys.modules.setdefault("voice_assistant", pkg)
    sys.modules.setdefault("voice_assistant.core", core)


def _pages_mixin():
    from gui.onboarding_pages import PagesMixin
    return PagesMixin


class AtomicWriteLockTests(unittest.TestCase):
    def test_transient_lock_retries_and_lands(self):
        from core import store_base
        with tempfile.TemporaryDirectory() as td:
            target = pathlib.Path(td) / "store.json"
            target.write_text("old", encoding="utf-8")
            real_replace = os.replace
            calls = {"n": 0}

            def flaky(src, dst):
                calls["n"] += 1
                if calls["n"] < 3:
                    raise PermissionError("locked by antivirus")
                return real_replace(src, dst)

            with mock.patch.object(store_base.os, "replace", flaky), \
                    mock.patch.object(store_base.time, "sleep",
                                      lambda _s: None):
                store_base.atomic_write(target, "new")
            self.assertEqual(target.read_text(encoding="utf-8"), "new")
            self.assertEqual(calls["n"], 3)

    def test_persistent_lock_raises_and_original_intact(self):
        from core import store_base
        with tempfile.TemporaryDirectory() as td:
            target = pathlib.Path(td) / "store.json"
            target.write_text("old", encoding="utf-8")
            with mock.patch.object(
                    store_base.os, "replace",
                    side_effect=PermissionError("locked")), \
                    mock.patch.object(store_base.time, "sleep",
                                      lambda _s: None):
                with self.assertRaises(PermissionError):
                    store_base.atomic_write(target, "new")
            self.assertEqual(target.read_text(encoding="utf-8"), "old")
            self.assertEqual(list(pathlib.Path(td).glob(".tmp-*")), [])

    def test_env_replace_retries_transient_lock(self):
        from core import config_env
        real_replace = os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] < 2:
                raise PermissionError("locked")
            return real_replace(src, dst)

        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "a.tmp"
            dst = pathlib.Path(td) / ".env"
            src.write_text("K=1\n", encoding="utf-8")
            with mock.patch.object(config_env.os, "replace", flaky), \
                    mock.patch.object(config_env.time, "sleep",
                                      lambda _s: None):
                config_env._replace_with_lock_retry(src, dst)
            self.assertEqual(dst.read_text(encoding="utf-8"), "K=1\n")


class FatalMessageTests(unittest.TestCase):
    def _message(self, exc):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "vyuk_main_hostile", ROOT / "main.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod._fatal_startup_message(type(exc), exc)

    def test_disk_full_names_freeing_space_not_reinstall(self):
        msg = self._message(OSError(errno.ENOSPC, "No space left"))
        self.assertIn("disk is full", msg)
        self.assertIn("Free up some space", msg)
        self.assertNotIn("reinstall", msg.lower())

    def test_permission_names_antivirus_not_reinstall(self):
        msg = self._message(PermissionError(errno.EACCES, "denied"))
        self.assertIn("antivirus", msg)
        self.assertIn("Reinstalling will not fix", msg)

    def test_unknown_keeps_support_path(self):
        msg = self._message(RuntimeError("boom"))
        self.assertIn("vyuk.support@gmail.com", msg)


@unittest.skipUnless(_QT, "no Qt in this interpreter")
class MicNoDeviceTests(unittest.TestCase):
    def _stub(self, known, count):
        stub = types.SimpleNamespace()
        stub._mic_inputs_known = known
        stub._mic_input_count = count
        stub._mic_ask_block = QLabel()
        stub._mic_status = QLabel()
        stub._mic_off_note = QLabel()
        stub._mic_settings_btn = QPushButton()
        stub._audition_btn = QPushButton()
        stub._audition_btn.setCheckable(True)
        stub.ob_mic_combo = QComboBox()
        stub._walk_grants = {}
        stub._refresh_download_status = lambda: None
        return stub

    def test_no_mic_disables_test_and_says_next_step(self):
        mixin = _pages_mixin()
        stub = self._stub(True, 0)
        with mock.patch(
                "gui.onboarding_pages.permission_grants") as grants:
            grants.mic_first_use_ask_needed.return_value = False
            grants.get_state.return_value = "granted"
            grants.has_session_grant.return_value = False
            grants.permission_never_decided.return_value = False
            mixin._refresh_mic_page(stub)
        self.assertFalse(stub._audition_btn.isEnabled())
        self.assertIn("No microphone was found",
                      stub._mic_status.text())
        self.assertIn("type", stub._mic_status.text())
        self.assertFalse(stub._mic_off_note.isVisible())

    def test_unknown_devices_do_not_claim_no_mic(self):
        mixin = _pages_mixin()
        stub = self._stub(False, 0)
        with mock.patch(
                "gui.onboarding_pages.permission_grants") as grants:
            grants.mic_first_use_ask_needed.return_value = False
            grants.get_state.return_value = "granted"
            grants.has_session_grant.return_value = False
            grants.permission_never_decided.return_value = False
            mixin._refresh_mic_page(stub)
        self.assertTrue(stub._audition_btn.isEnabled())
        self.assertIn("Press Test microphone",
                      stub._mic_status.text())


@unittest.skipUnless(_QT, "no Qt in this interpreter")
class SetupFailedTests(unittest.TestCase):
    def _stub(self):
        stub = types.SimpleNamespace()
        stub._setup_rows = {s: QLabel("Waiting") for s in
                            ("ears", "voice", "brain")}
        stub.setup_progress = QProgressBar()
        stub.setup_body = QLabel()
        stub.setup_note = QLabel()
        stub.btn_setup_pause = QPushButton()
        stub._setup_body_text = lambda done=False: "body"
        return stub

    def _refresh(self, stub, progress):
        mixin = _pages_mixin()
        fake = types.SimpleNamespace(
            pack_progress=lambda: progress,
            format_bytes=lambda n: f"{n} B")
        with mock.patch.dict(sys.modules, {
                "voice_assistant.core.gui_facade":
                types.SimpleNamespace(local_assets=fake,
                                      format_bytes=fake.format_bytes)}):
            mixin._refresh_setup_page(stub)

    def test_failed_download_never_reads_waiting_or_downloading(self):
        stub = self._stub()
        progress = {
            "complete": False, "state": "failed",
            "overall_pct": 10, "last_error": "no connection",
            "stages": [
                {"stage": "ears", "state": "partial",
                 "done_bytes": 5, "total_bytes": 50, "pct": 10,
                 "error": "no connection"},
                {"stage": "voice", "state": "waiting",
                 "done_bytes": 0, "total_bytes": None, "pct": None,
                 "error": None},
                {"stage": "brain", "state": "waiting",
                 "done_bytes": 0, "total_bytes": None, "pct": None,
                 "error": None},
            ]}
        self._refresh(stub, progress)
        self.assertIn("Failed", stub._setup_rows["ears"].text())
        self.assertIn("Setup download failed", stub.setup_note.text())
        self.assertIn("free disk space", stub.setup_note.text())
        self.assertIn("finish setup now", stub.setup_note.text())
        self.assertFalse(stub.btn_setup_pause.isVisible())

    def test_not_started_never_claims_downloading(self):
        stub = self._stub()
        progress = {
            "complete": False, "state": "idle",
            "overall_pct": None, "last_error": None,
            "stages": [
                {"stage": s, "state": "waiting", "done_bytes": 0,
                 "total_bytes": None, "pct": None, "error": None}
                for s in ("ears", "voice", "brain")]}
        self._refresh(stub, progress)
        self.assertIn("has not started yet", stub.setup_note.text())


@unittest.skipUnless(_QT, "no Qt in this interpreter")
class PersistFailureTests(unittest.TestCase):
    def test_failed_env_saves_are_named_not_swallowed(self):
        from gui.onboarding_flow import FlowMixin
        stub = types.SimpleNamespace(
            profile_choice="desktop", _pending_name="Aayur",
            _pending_home_city="", brain_choice="local",
            _download_deferred=False,
            _download_metered_deferred=False)
        stub._record_persist_failure = (
            lambda label: FlowMixin._record_persist_failure(stub, label))
        facade = types.SimpleNamespace(
            save_env_setting=mock.Mock(
                side_effect=PermissionError("read-only install dir")),
            qsettings_set=mock.Mock())
        with mock.patch.dict(sys.modules, {
                "voice_assistant.core.gui_facade": facade}), \
                mock.patch("gui.onboarding_flow.qsettings_set_noted",
                           lambda *a, **k: True):
            FlowMixin._persist_profile_choice(stub)
            FlowMixin._persist_name_choice(stub)
            FlowMixin._persist_brain_choice(stub)
        msg = FlowMixin.persist_failure_message(stub)
        self.assertIn("tool profile", msg)
        self.assertIn("your name", msg)
        self.assertIn("brain choice", msg)
        self.assertIn("will reset next time", msg)
        self.assertIn("Settings", msg)

    def test_no_failures_no_message(self):
        from gui.onboarding_flow import FlowMixin
        stub = types.SimpleNamespace()
        self.assertEqual(FlowMixin.persist_failure_message(stub), "")


class TermsLockedTests(unittest.TestCase):
    def test_record_failure_raises_and_gate_stays_closed(self):
        from core import terms
        with tempfile.TemporaryDirectory() as td:
            blocker = pathlib.Path(td) / "blocked"
            blocker.write_text("x", encoding="utf-8")
            with self.assertRaises(OSError):
                terms.record_acceptance(str(blocker / "data"))
            self.assertFalse(terms.may_proceed(str(blocker / "data")))

    def test_wrong_clock_still_records_and_proceeds(self):
        from core import terms
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(
                    terms, "_utcnow",
                    return_value="1999-01-01T00:00:00Z"):
                terms.record_acceptance(td)
            self.assertTrue(terms.may_proceed(td))


class WriteProbeTests(unittest.TestCase):
    def test_locked_stale_probe_does_not_block_writable_dir(self):
        from core import config
        with tempfile.TemporaryDirectory() as td:
            stale = pathlib.Path(td) / ".vyuk_write_probe"
            stale.write_text("stale", encoding="utf-8")
            config._ensure_writable(pathlib.Path(td))

    def test_unwritable_dir_still_raises(self):
        from core import config
        with tempfile.TemporaryDirectory() as td:
            blocker = pathlib.Path(td) / "file"
            blocker.write_text("x", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                config._ensure_writable(blocker / "data")


if __name__ == "__main__":
    unittest.main()
