"""Round-2 N4 FAIL 3, current surface: the mic page is stale
within the same walk.

The wizard builds all pages once at construction, so the mic
page must re-read the live grant every time it is shown: a
grant or denial made elsewhere (Settings, the ask itself)
must be what the page shows on the next show, forward or
back. The permissions summary page that used to carry the
mic row is deleted (None sentinel); the row lives in
Settings Privacy, and the walk surface is the mic page
itself, refreshed by _sync_nav on show.

Qt tests need PySide6 (the .venv-qt interpreter); on an
interpreter without it they skip, following the programme's
standing optional-dependency skips. The grants store is pointed
at a temp dir per test; the record-family store is guarded by
_DataGuard (consumers-batch pattern) so Activity lines written
during a test are restored after it.
"""

import os
import pathlib
import sys
import tempfile
import types as _types_mod
import unittest
from unittest import mock  # noqa: F401  (kept for parity with the suite)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Lab has no PortAudio: stub sounddevice (mirrors
# test_mic_first_use_ask.py / test_micfix.py).
try:
    import sounddevice  # noqa: F401
except Exception:  # noqa: BLE001 — lab has no PortAudio
    _fake_sd = _types_mod.ModuleType("sounddevice")
    sys.modules["sounddevice"] = _fake_sd


class _FakeStream:
    """Stand-in for sd.InputStream/OutputStream."""

    instances = []

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.started = False
        self.closed = False
        _FakeStream.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True


class _FakeDefault:
    device = (0, 0)


class _FakeSD:
    InputStream = _FakeStream
    OutputStream = _FakeStream
    default = _FakeDefault()

    @staticmethod
    def query_devices(kind=None):
        devs = [{"name": "Fake Mic", "max_input_channels": 2},
                {"name": "Fake Speaker", "max_input_channels": 0}]
        if kind == "input":
            return {"name": "Fake Mic"}
        return devs


if "sounddevice" in sys.modules and not hasattr(
        sys.modules["sounddevice"], "InputStream"):
    _sdmod = sys.modules["sounddevice"]
    _sdmod.InputStream = _FakeStream
    _sdmod.OutputStream = _FakeStream
    _sdmod.query_devices = _FakeSD.query_devices
    _sdmod.default = _FakeDefault()

try:
    from PySide6.QtWidgets import QApplication as _QA
    _QT = True
except Exception:  # noqa: BLE001 — PySide6 absent on sys
    _QA = None
    _QT = False

_APP = None
_VA_SNAPSHOT = None
OnboardingDialog = None
QApplication = None


def setUpModule():
    """Mirror test_onboarding_mic's voice_assistant.* alias.

    gui/onboarding*.py imports voice_assistant.core.* (pre-split
    paths); the tree layout is top-level core/ + gui/, so the
    alias maps voice_assistant -> tree root. The GUI imports
    happen here, after the alias — module-level imports would
    run before it. Snapshot discipline: restore prior entries
    on teardown so a co-run suite's cached modules survive.
    """
    global _APP, _VA_SNAPSHOT, _QT
    global OnboardingDialog, QApplication
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    if not _QT:
        return
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    try:
        from gui.onboarding import (  # noqa: E402
            OnboardingDialog as _OD)
        OnboardingDialog = _OD
        QApplication = _QA
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        _QT = False


def tearDownModule():
    global _VA_SNAPSHOT
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        del sys.modules[key]
    if _VA_SNAPSHOT is not None:
        sys.modules.update(_VA_SNAPSHOT)
    _VA_SNAPSHOT = None


class _DataGuard:
    """Restore data/ after a test (consumers-batch pattern)."""

    def _scan(self):
        found = {}
        for path in sorted((ROOT / "data").rglob("*")):
            if path.is_file():
                try:
                    found[path.relative_to(ROOT / "data")] = \
                        path.read_bytes()
                except OSError:
                    pass
        return found

    def __enter__(self):
        self._saved = self._scan()
        return self

    def __exit__(self, *exc):
        current = self._scan()
        for rel in current:
            if rel not in self._saved:
                try:
                    ((ROOT / "data") / rel).unlink()
                except OSError:
                    pass
        for rel, data in self._saved.items():
            path = (ROOT / "data") / rel
            try:
                if not path.exists() or path.read_bytes() != data:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            except OSError:
                pass
        return False


class _StoreMixin(unittest.TestCase):
    # LAB NAMESPACE NOTE (mirrors test_onboarding_mic.py): the
    # GUI code reads permission_grants through the
    # `voice_assistant.core` alias, while the flat test world
    # imports `core.permission_grants` — two module instances
    # with separate path overrides (the dual-import trap). These
    # tests therefore drive the ALIASED module — the one the GUI
    # code actually reads — and assert on it.
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self._store = pathlib.Path(self._tmp.name) \
            / "permission_grants.json"
        from voice_assistant.core import (  # noqa: E402
            permission_grants as _pga)
        self.pga = _pga
        self._pg_mods = [self.pga]
        for _loaded in list(sys.modules.values()):
            _cand = getattr(_loaded, "__dict__", {}).get(
                "permission_grants")
            if (_cand is not None
                    and hasattr(_cand, "set_path_override")
                    and all(_cand is not m
                            for m in self._pg_mods)):
                self._pg_mods.append(_cand)
        for _mod in self._pg_mods:
            _mod.set_path_override(self._store)
            _mod.clear_session_grants()
        self._guard = _DataGuard()
        self._guard.__enter__()
        self._saved_hooks = list(self.pga._mic_teardown_hooks)

    def tearDown(self):
        self._guard.__exit__()
        for _mod in self._pg_mods:
            _mod.clear_session_grants()
            _mod.clear_path_override()
        self.pga._mic_teardown_hooks[:] = self._saved_hooks
        self._tmp.cleanup()
        super().tearDown()

    def _grant(self, state):
        self.assertTrue(self.pga.set_permission_state(
            "microphone", state, via="settings"))


@unittest.skipUnless(_QT, "Qt unavailable")
class MicRowRefreshTests(_StoreMixin):
    """The mic page follows the live state on every show -
    forward, back, and repeated."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _dialog(self):
        facade = sys.modules["voice_assistant.core.gui_facade"]
        with mock.patch.object(
                facade.audio_manager, "get_devices",
                return_value={"inputs": [{"name": "Test mic",
                                           "index": 0}],
                              "outputs": []}):
            dlg = OnboardingDialog()
        self.addCleanup(dlg.deleteLater)
        return dlg

    def _show_mic(self, dlg):
        dlg.pages.setCurrentWidget(dlg._mic_page)
        dlg._sync_nav()

    def _leave_mic(self, dlg):
        dlg.pages.setCurrentWidget(dlg._hello_page)
        dlg._sync_nav()

    def _assert_on(self, dlg):
        self.assertEqual(dlg.mic_state, "granted")
        self.assertTrue(dlg._mic_ask_block.isHidden())
        self.assertTrue(dlg._audition_btn.isEnabled())
        self.assertTrue(dlg.ob_mic_combo.isEnabled())
        self.assertEqual(dlg._mic_status.text(),
                         "Press Test microphone, then speak.")
        self.assertTrue(dlg._mic_off_note.isHidden())
        self.assertTrue(dlg._mic_settings_btn.isHidden())

    def _assert_off(self, dlg):
        self.assertEqual(dlg.mic_state, "denied")
        self.assertFalse(dlg._audition_btn.isEnabled())
        self.assertFalse(dlg.ob_mic_combo.isEnabled())
        self.assertEqual(dlg._mic_status.text(), "")
        self.assertFalse(dlg._mic_off_note.isHidden())
        self.assertIn("microphone is switched off",
                      dlg._mic_off_note.text())
        self.assertFalse(dlg._mic_settings_btn.isHidden())

    def test_granted_before_show_reads_on(self):
        self._grant("granted")
        dlg = self._dialog()
        self.assertIsNone(dlg._permissions_page)
        self._show_mic(dlg)
        self._assert_on(dlg)

    def test_denied_before_show_reads_off(self):
        self._grant("denied")
        dlg = self._dialog()
        self._show_mic(dlg)
        self._assert_off(dlg)
        self.assertTrue(dlg._mic_ask_block.isHidden())

    def test_grant_between_shows_followed_on_second_show(self):
        dlg = self._dialog()
        self._show_mic(dlg)
        self.assertEqual(dlg.mic_state, "denied")
        self.assertFalse(dlg._mic_ask_block.isHidden())
        self.assertFalse(dlg._audition_btn.isEnabled())
        dlg._mic_ask_buttons["always"].click()
        self.assertEqual(self.pga.get_state("microphone"),
                         "granted")
        self._leave_mic(dlg)
        self._show_mic(dlg)
        self._assert_on(dlg)

    def test_deny_between_shows_followed_on_second_show(self):
        self._grant("granted")
        dlg = self._dialog()
        self._show_mic(dlg)
        self._assert_on(dlg)
        self._grant("denied")
        self._leave_mic(dlg)
        self._show_mic(dlg)
        self._assert_off(dlg)

    def test_back_navigation_also_refreshes(self):
        dlg = self._dialog()
        self._show_mic(dlg)
        self.assertEqual(dlg.mic_state, "denied")
        self.assertFalse(dlg._mic_ask_block.isHidden())
        self._grant("granted")
        dlg._back()
        self.assertIs(dlg.pages.currentWidget(),
                      dlg._signin_page)
        dlg._advance_without_signin()
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)
        self._assert_on(dlg)

    def test_show_never_writes_the_store(self):
        self._grant("granted")
        before = self._store.read_bytes()
        dlg = self._dialog()
        self._show_mic(dlg)
        self._leave_mic(dlg)
        self._show_mic(dlg)
        self.assertEqual(self._store.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
