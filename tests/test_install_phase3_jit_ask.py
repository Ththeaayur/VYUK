"""Installer Phase 3, slice C — runtime just-in-time permission ask.

The wizard's camera / screen / files ask pages (``_page_ask``) never
fire at runtime, and no runtime call existed. This file pins the
runtime call that replaces them at the funnel gate — for CAMERA
only — plus the evidence for why screen/files have no ask here:

* Camera: first use reaches ``_exec_permission`` undecided
  (fail-closed) and refused with no ask anywhere on the path.
  The gate now asks once: grant proceeds, decline records a
  durable denial and refuses with the Settings pointer, and the
  second use never re-asks.
* Screen / files: first use does NOT reach the gate undecided —
  "unknown" passes ``check_tool`` by design, the plain look and
  file reads run free (Tier-0), and the save path already has a
  per-session capture ask. ``test_screen_and_files_never_ask``
  pins that the gate passes them without calling the handler;
  the carry-forward (a files folder-picker ask, a screen ask
  that would overturn the Tier-0 design) is recorded in
  ``core/permission_jit_ask``'s docstring, not built here.

Harness notes (Phase 2 hazards, do not repeat): the grants store
is pointed at a temp file per test through the
``permission_grants`` test seam (``set_path_override``) — the
real ``data/`` dir is never touched and never snapshotted (no
copytree of ``data/``: it holds a 2.38 GB GGUF ``.part``). The
gate tests drive ``_exec_permission`` directly on a bare mixin
instance (the ``test_silentloss_t8.BrowserRefusalTests`` idiom),
so no camera handler ever runs. The one full-funnel test drives
``tools.execute("webcam_snapshot", {})`` on the DECLINE path
only — the call refuses at the gate, so no camera stack runs.
"""
import os
import pathlib
import sys
import tempfile
import threading
import time
import types as _types_mod
import unittest
from types import SimpleNamespace

TREE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TREE))
if str(TREE.parent) not in sys.path:
    sys.path.insert(0, str(TREE.parent))

# Synthesise the voice_assistant package alias (F2 shape) BEFORE
# any voice_assistant.* import.
if "voice_assistant" not in sys.modules:
    _pkg = _types_mod.ModuleType("voice_assistant")
    _pkg.__path__ = [str(TREE)]
    sys.modules["voice_assistant"] = _pkg
if "voice_assistant.core" not in sys.modules:
    _core = _types_mod.ModuleType("voice_assistant.core")
    _core.__path__ = [str(TREE / "core")]
    sys.modules["voice_assistant.core"] = _core
if "voice_assistant.gui" not in sys.modules:
    _gui = _types_mod.ModuleType("voice_assistant.gui")
    _gui.__path__ = [str(TREE / "gui")]
    sys.modules["voice_assistant.gui"] = _gui

try:
    import sounddevice  # noqa: F401
except Exception:  # noqa: BLE001 — lab has no PortAudio
    _fake_sd = _types_mod.ModuleType("sounddevice")
    sys.modules["sounddevice"] = _fake_sd

from core import permission_grants as pg  # noqa: E402
from core import permission_jit_ask as jit  # noqa: E402
from core.funnel import tools_registry_exec_gates as gates_mod  # noqa: E402

try:
    from PySide6.QtCore import Qt as _Qt  # noqa: F401
    from PySide6.QtWidgets import QApplication as _QA
    _QT = True
except Exception:  # noqa: BLE001 — PySide6 absent on sys
    _QA = None
    _QT = False

_APP = None
_VA_SNAPSHOT = None


def setUpModule():
    """Mirror test_mic_first_use_ask's QApplication + alias setup."""
    global _APP, _VA_SNAPSHOT
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    if not _QT:
        return
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if _QA.instance() is None:
        _APP = _QA(sys.argv)


def tearDownModule():
    global _VA_SNAPSHOT
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        del sys.modules[key]
    if _VA_SNAPSHOT is not None:
        sys.modules.update(_VA_SNAPSHOT)
    _VA_SNAPSHOT = None


CAM_NEVER_MSG = (
    "Camera has never been granted, so this capability was refused "
    "— nothing was run. To use it, switch camera on in Settings.")
CAM_DENIED_MSG = (
    "Camera is switched off in Settings, so this capability was "
    "refused — nothing was run. To use it again, switch camera "
    "back on in Settings.")
MIC_NEVER_MSG = (
    "Microphone has never been granted, so this capability was "
    "refused — nothing was run. To use it, switch microphone on "
    "in Settings.")


class _StoreIsolation(unittest.TestCase):
    """Temp grants store per test; the real data/ is never touched.

    Dual-copy seam (test-only, not a product bug — see the
    updates Phase 3 log): the ``voice_assistant.*`` alias loads
    SECOND copies of the core modules (``voice_assistant.core.
    permission_grants`` vs ``core.permission_grants``), and GUI +
    funnel code reached through the alias reads those copies. The
    store override is therefore mirrored onto both copies here,
    so gate tests (core copy) and dialog / full-funnel tests (VA
    copy) all see the same temp store. Handler registration is
    NOT mirrored — each test registers its fake on the copy its
    code path consults (``jit`` for core/gate tests, ``self._va_jit``
    for full-funnel tests).
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="p3_jit_ask_")
        _store = pathlib.Path(self._tmp.name) / "permission_grants.json"
        pg.set_path_override(_store)
        pg.clear_session_grants()
        jit.clear_handler()
        self._va_pg = None
        self._va_jit = None
        try:
            from voice_assistant.core import (
                permission_grants as _va_pg)
            from voice_assistant.core import (
                permission_jit_ask as _va_jit)
            self._va_pg = _va_pg
            self._va_jit = _va_jit
            _va_pg.set_path_override(_store)
            _va_pg.clear_session_grants()
            _va_jit.clear_handler()
        except Exception:  # noqa: BLE001 — VA copy optional here
            pass
        super().setUp()

    def tearDown(self):
        jit.clear_handler()
        pg.clear_session_grants()
        pg.clear_path_override()
        if self._va_jit is not None:
            self._va_jit.clear_handler()
        if self._va_pg is not None:
            self._va_pg.clear_session_grants()
            self._va_pg.clear_path_override()
        self._tmp.cleanup()
        super().tearDown()


class _GateHarness:
    """Bare _exec_permission (test_silentloss_t8 idiom)."""

    def __init__(self):
        self.gates = object.__new__(
            gates_mod.ToolRegistryExecGatesMixin)
        self.lines = []
        self.gates._log_activity = (
            lambda name, status: self.lines.append((name, status)))

    def call(self, tool):
        ctx = SimpleNamespace(
            name=tool, args={},
            _audit_gate={"value": "free", "request_id": None},
            _audited=lambda result: result)
        return self.gates._exec_permission(ctx)


class JitAskCoreTests(_StoreIsolation):
    """The ask module on its own: answers, writes, once-only."""

    def test_grant_answer_writes_granted(self):
        self.assertTrue(jit.apply_answer("camera", "granted"))
        self.assertEqual(pg.get_state("camera"), "granted")

    def test_deny_answer_writes_denied(self):
        self.assertTrue(jit.apply_answer("camera", "denied"))
        self.assertEqual(pg.get_state("camera"), "denied")

    def test_unknown_answer_writes_nothing(self):
        self.assertFalse(jit.apply_answer("camera", "maybe"))
        self.assertFalse(jit.apply_answer("camera", None))
        self.assertTrue(pg.permission_never_decided("camera"))

    def test_screen_and_files_are_not_jit_asked(self):
        # The JIT set is camera-only by design (see the module
        # docstring): a screen/files ask must never be requested
        # or recorded through this path.
        calls = []
        jit.register_handler(
            lambda pid: calls.append(pid) or "granted")
        self.assertFalse(jit.ask_once("screen"))
        self.assertFalse(jit.ask_once("files"))
        self.assertEqual(calls, [])
        self.assertTrue(pg.permission_never_decided("screen"))
        self.assertTrue(pg.permission_never_decided("files"))

    def test_ask_once_returns_false_on_decline(self):
        # A recorded decline is not a grant: ask_once is False,
        # so the gate never mistakes it for a proceed.
        jit.register_handler(lambda pid: "denied")
        self.assertFalse(jit.ask_once("camera"))
        self.assertEqual(pg.get_state("camera"), "denied")

    def test_no_handler_is_no_decision(self):
        self.assertIsNone(jit.request_answer("camera"))
        self.assertFalse(jit.ask_once("camera"))
        self.assertTrue(pg.permission_never_decided("camera"))

    def test_timeout_is_not_a_decision(self):
        # A handler that never answers: the ask times out, and
        # NOTHING is recorded — a later use asks again.
        jit.register_handler(lambda pid: time.sleep(30))
        self.assertIsNone(jit.request_answer("camera", timeout_s=0.2))
        self.assertTrue(pg.permission_never_decided("camera"))
        self.assertFalse(jit.ask_once("camera", timeout_s=0.2))
        self.assertTrue(pg.permission_never_decided("camera"))

    def test_handler_error_is_no_decision(self):
        def _boom(pid):
            raise RuntimeError("popup broke")

        jit.register_handler(_boom)
        self.assertIsNone(jit.request_answer("camera"))
        self.assertFalse(jit.ask_once("camera"))
        self.assertTrue(pg.permission_never_decided("camera"))

    def test_concurrent_first_use_asks_once(self):
        calls = []

        def _slow(pid):
            calls.append(pid)
            time.sleep(0.3)
            return "granted"

        jit.register_handler(_slow)
        results = []
        threads = [threading.Thread(
            target=lambda: results.append(jit.ask_once("camera")))
            for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(results, [True, True])
        self.assertEqual(calls, ["camera"])
        self.assertEqual(pg.get_state("camera"), "granted")


class JitAskGateTests(_StoreIsolation):
    """The funnel gate: ask once, grant proceeds, decline refuses."""

    def _gate_with_handler(self, answer):
        calls = []
        jit.register_handler(
            lambda pid: calls.append(pid) or answer)
        return _GateHarness(), calls

    def test_first_use_ask_appears_once_and_grant_proceeds(self):
        gate, calls = self._gate_with_handler("granted")
        # First use: the ask fires, the grant lands, the call
        # proceeds past the gate (None) with the grant logged.
        self.assertIsNone(gate.call("webcam_snapshot"))
        self.assertEqual(calls, ["camera"])
        self.assertEqual(pg.get_state("camera"), "granted")
        self.assertIn(("webcam_snapshot",
                       "permission granted at first-use ask"),
                      gate.lines)
        # Second use: no re-ask, still proceeds.
        self.assertIsNone(gate.call("webcam_snapshot"))
        self.assertEqual(calls, ["camera"])
        self.assertIsNone(gate.call("describe_camera_view"))
        self.assertEqual(calls, ["camera"])

    def test_decline_refuses_cleanly_with_settings_pointer(self):
        gate, calls = self._gate_with_handler("denied")
        result = gate.call("webcam_snapshot")
        self.assertEqual(result.get("kind"), "refused")
        self.assertEqual(result.get("message"), CAM_DENIED_MSG)
        self.assertEqual(result.get("permission_id"), "camera")
        self.assertEqual(pg.get_state("camera"), "denied")

    def test_second_use_after_decline_does_not_re_ask(self):
        gate, calls = self._gate_with_handler("denied")
        first = gate.call("webcam_snapshot")
        self.assertEqual(first.get("message"), CAM_DENIED_MSG)
        self.assertEqual(calls, ["camera"])
        # Second use: the stored denial refuses with the Settings
        # pointer — the handler is never consulted again.
        second = gate.call("webcam_snapshot")
        self.assertEqual(second.get("kind"), "refused")
        self.assertEqual(second.get("message"), CAM_DENIED_MSG)
        self.assertEqual(calls, ["camera"])

    def test_no_handler_refuses_with_never_granted_wording(self):
        gate = _GateHarness()
        result = gate.call("webcam_snapshot")
        self.assertEqual(result.get("kind"), "refused")
        self.assertEqual(result.get("message"), CAM_NEVER_MSG)

    def test_already_decided_never_asks(self):
        gate, calls = self._gate_with_handler("granted")
        self.assertTrue(pg.set_permission_state(
            "camera", "granted", via="settings", how="Settings"))
        self.assertIsNone(gate.call("webcam_snapshot"))
        self.assertEqual(calls, [])
        self.assertTrue(pg.set_permission_state(
            "camera", "denied", via="settings", how="Settings"))
        result = gate.call("webcam_snapshot")
        self.assertEqual(result.get("message"), CAM_DENIED_MSG)
        self.assertEqual(calls, [])

    def test_microphone_is_not_asked_at_the_gate(self):
        # The mic's first-use ask lives at Connect, not here:
        # a fresh-install mic call refuses with the never-granted
        # wording and the JIT handler is never consulted.
        gate, calls = self._gate_with_handler("granted")
        result = gate.call("record_audio")
        self.assertEqual(result.get("kind"), "refused")
        self.assertEqual(result.get("message"), MIC_NEVER_MSG)
        self.assertEqual(calls, [])

    def test_screen_and_files_never_ask_at_the_gate(self):
        # Carry-forward evidence, pinned: never-decided screen /
        # files read "unknown" and pass check_tool, so the gate
        # passes them with no ask — there is no funnel choke
        # point for a JIT ask to hang on.
        gate, calls = self._gate_with_handler("granted")
        self.assertIsNone(gate.call("take_screenshot"))
        self.assertIsNone(gate.call("screen_look"))
        self.assertIsNone(gate.call("read_file"))
        self.assertEqual(calls, [])
        self.assertTrue(pg.permission_never_decided("screen"))
        self.assertTrue(pg.permission_never_decided("files"))


class FullFunnelTests(_StoreIsolation):
    """One end-to-end proof: execute() reaches the gate's ask."""

    @classmethod
    def setUpClass(cls):
        from voice_assistant.core.funnel import tools_registry as va_reg
        from voice_assistant.core import tool_receipts as va_receipts
        from core import injection as _inj
        from core.funnel import rule_of_two as _rot

        cls._reg = va_reg
        cls._receipts = va_receipts
        cls._inj = _inj
        cls._rot = _rot
        super().setUpClass()

    def setUp(self):
        super().setUp()
        self._rtmp = tempfile.TemporaryDirectory(prefix="p3_jit_rx_")
        self._receipts.install_store(
            pathlib.Path(self._rtmp.name) / "tool_receipts.jsonl")
        self._receipts.reset_receipt_degraded()

    def tearDown(self):
        self._receipts.reset_default()
        self._receipts.reset_receipt_degraded()
        self._rtmp.cleanup()
        super().tearDown()

    def test_execute_decline_refuses_with_settings_pointer(self):
        # The funnel reached through the voice_assistant alias
        # consults the VA copies of the jit/grant modules, so the
        # fake handler and the store assertions use those copies.
        va_jit = self._va_jit
        va_pg = self._va_pg
        self.assertIsNotNone(va_jit, "VA jit copy did not load")
        self.assertIsNotNone(va_pg, "VA grants copy did not load")
        self._inj.clear_taint(force=True)
        self._rot.reset_for_tests()
        va_jit.register_handler(lambda pid: "denied")
        result = self._reg.tools.execute("webcam_snapshot", {})
        self.assertEqual(result.get("kind"), "refused")
        self.assertEqual(result.get("message"), CAM_DENIED_MSG)
        self.assertEqual(va_pg.get_state("camera"), "denied")
        # And the second execute still refuses without re-asking.
        calls = []
        va_jit.register_handler(
            lambda pid: calls.append(pid) or "granted")
        again = self._reg.tools.execute("webcam_snapshot", {})
        self.assertEqual(again.get("message"), CAM_DENIED_MSG)
        self.assertEqual(calls, [])


@unittest.skipUnless(_QT, "PySide6 needed for the dialog tests")
class JitAskDialogTests(_StoreIsolation):
    """The camera dialog: the wizard's copy, Yes default, choices."""

    def setUp(self):
        super().setUp()
        from gui.window_services_confirm import ServicesConfirmMixin
        from PySide6.QtWidgets import QWidget

        class _Host(ServicesConfirmMixin, QWidget):
            pass

        self._host = _Host()
        self._host.show()

    def tearDown(self):
        try:
            self._host.close()
            self._host.deleteLater()
        except Exception:  # noqa: BLE001 — teardown never fails
            pass
        super().tearDown()

    def _buttons_by_text(self, dlg):
        from PySide6.QtWidgets import QPushButton

        found = {}
        for btn in dlg.findChildren(QPushButton):
            found[btn.text()] = btn
        return found

    def test_dialog_reuses_the_wizard_ask_copy(self):
        from core import first_run_asks as _asks

        copy = _asks.ASK_COPY["camera"]
        dlg, choice = self._host._build_permission_jit_dialog("camera")
        try:
            from PySide6.QtWidgets import QLabel

            texts = [lbl.text() for lbl in dlg.findChildren(QLabel)]
            self.assertIn(copy["title"], texts)
            self.assertIn(copy["body"], texts)
            btns = self._buttons_by_text(dlg)
            self.assertEqual(set(btns), set(copy["buttons"]))
            # The decline consequence is stated, not implied.
            self.assertTrue(any("won't ask again" in t for t in texts))
            self.assertTrue(any("Settings" in t and "Permissions" in t
                                for t in texts))
            self.assertEqual(choice, [])
        finally:
            dlg.close()

    def test_yes_is_default_and_holds_focus(self):
        dlg, choice = self._host._build_permission_jit_dialog("camera")
        try:
            dlg.show()
            _QA.instance().processEvents()
            btns = self._buttons_by_text(dlg)
            self.assertTrue(btns["Yes"].isDefault())
            self.assertTrue(btns["Yes"].hasFocus())
            self.assertFalse(btns["Not now"].isDefault())
        finally:
            dlg.close()

    def test_click_yes_is_granted(self):
        dlg, choice = self._host._build_permission_jit_dialog("camera")
        try:
            self._buttons_by_text(dlg)["Yes"].click()
            self.assertEqual(choice, ["granted"])
        finally:
            dlg.close()

    def test_click_not_now_is_denied(self):
        dlg, choice = self._host._build_permission_jit_dialog("camera")
        try:
            self._buttons_by_text(dlg)["Not now"].click()
            self.assertEqual(choice, ["denied"])
        finally:
            dlg.close()

    def _marshal_host(self):
        """Wire the host's handler/slot through a real Qt signal."""
        from PySide6.QtCore import QObject, Signal

        host = self._host

        class _Signals(QObject):
            permission_ask_requested = Signal(str)

        host.signals = _Signals()
        host.signals.permission_ask_requested.connect(
            host._on_permission_ask_requested)
        host._jit_ask_lock = threading.Lock()
        host._jit_ask_event = None
        host._jit_ask_result = None
        return host

    def _pump_until(self, thread, timeout_s=10.0):
        deadline = time.time() + timeout_s
        while thread.is_alive() and time.time() < deadline:
            _QA.instance().processEvents()
            time.sleep(0.01)
        thread.join(timeout=5)
        return not thread.is_alive()

    def _click_when_ready(self, label):
        """Re-arming timer: click `label` as soon as the dialog exists."""
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QPushButton

        host = self._host

        def _try():
            dlg = getattr(host, "_jit_ask_dialog", None)
            if dlg is None:
                QTimer.singleShot(50, _try)
                return
            for btn in dlg.findChildren(QPushButton):
                if btn.text() == label:
                    btn.click()
                    return
            QTimer.singleShot(50, _try)

        QTimer.singleShot(50, _try)

    def test_handler_marshal_yes_returns_granted(self):
        host = self._marshal_host()
        self._click_when_ready("Yes")
        answer = {}
        thread = threading.Thread(
            target=lambda: answer.update(
                value=host._jit_ask_handler("camera")))
        thread.start()
        self.assertTrue(self._pump_until(thread))
        self.assertEqual(answer.get("value"), "granted")

    def test_handler_marshal_close_without_choice_is_no_decision(self):
        from PySide6.QtCore import QTimer

        host = self._marshal_host()

        def _reject_when_ready():
            dlg = getattr(host, "_jit_ask_dialog", None)
            if dlg is None:
                QTimer.singleShot(50, _reject_when_ready)
                return
            dlg.reject()

        QTimer.singleShot(50, _reject_when_ready)
        answer = {}
        thread = threading.Thread(
            target=lambda: answer.update(
                value=host._jit_ask_handler("camera")))
        thread.start()
        self.assertTrue(self._pump_until(thread))
        self.assertIsNone(answer.get("value"))
        # Closing without choosing records nothing.
        self.assertTrue(pg.permission_never_decided("camera"))

    def test_slot_answers_without_popping_when_already_decided(self):
        host = self._marshal_host()
        self.assertTrue(pg.set_permission_state(
            "camera", "granted", via="settings", how="Settings"))

        def _boom(pid):
            raise AssertionError("decided permission must not pop")

        host._build_permission_jit_dialog = _boom
        host._jit_ask_event = threading.Event()
        host._on_permission_ask_requested("camera")
        self.assertTrue(host._jit_ask_event.is_set())
        self.assertEqual(host._jit_ask_result, "granted")


if __name__ == "__main__":
    unittest.main()
