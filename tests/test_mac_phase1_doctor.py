"""Mac Phase 1 — doctor.py Mac-awareness + TCC permission inventory.

Group C (2026-12-04). Verifies, on Linux only (no real Mac exists):

  * every Windows-only doctor check returns skip / not-applicable
    (PASS with "not applicable on macOS" wording), never FAIL, when
    the platform is faked to darwin;
  * the Python-version gate pins 3.12 on darwin (non-3.12 FAILs
    with the version found) while the Windows/Linux rule
    (>= 3.10) is byte-identical to before;
  * the permission inventory reports 'unknown' (never
    granted/denied) on Linux, never prompts, and never guesses;
  * a darwin doctor run has zero false FAILs.

Hermetic by design: checks take an explicit `platform`
argument, so sys.platform is NEVER patched globally (patching
it breaks stdlib imports such as urllib/_scproxy). The Python
version is faked by swapping sys.version_info only — a plain
module attribute, restored after every test.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import io
import os
import pathlib
import sys
import unittest
from collections import namedtuple

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TREE = pathlib.Path(__file__).resolve().parent.parent
_DOCTOR_PATH = TREE / "doctor.py"
_PERMS_PATH = TREE / "core" / "macos_permissions.py"

if str(TREE) not in sys.path:
    sys.path.insert(0, str(TREE))

# The 37 checks that existed before Mac Phase 1 — every one must
# still be present, under the same name, with the new check added.
_PREVIOUS_CHECKS = (
    "check_python", "check_layout", "check_process_load",
    "check_compile", "check_deps", "check_module_imports",
    "check_tool_registry", "check_pack_registrations", "check_brain",
    "check_memory_profile", "check_config", "check_gemini_key_tier",
    "check_oauth_codes", "check_cloud_doors", "check_data",
    "check_presence", "check_watchers", "check_tool_payload",
    "check_tool_router", "check_piper_voice", "check_ocr_engine",
    "check_real_chrome", "check_mcp_servers", "check_home_assistant",
    "check_capability_probes", "check_microphone", "check_mic_drops",
    "check_world", "check_secrets_storage", "check_data_egress",
    "check_integrity", "check_platform_backend", "check_learning",
    "check_assets", "check_state_files", "check_receipt_store",
    "check_write_proof", "check_failure_clusters",
)


def _load_doctor():
    spec = importlib.util.spec_from_file_location(
        "doctor_under_test", _DOCTOR_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_perms():
    spec = importlib.util.spec_from_file_location(
        "macos_permissions_under_test", _PERMS_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_check(doctor, fn, *args, **kwargs):
    """Run one check with stdout captured.

    Returns (counts, output, per-check outcomes). Resets the
    module's counters first, exactly as main() does per run."""
    doctor._counts = {"PASS": 0, "WARN": 0, "FAIL": 0}
    doctor._check_outcomes = {}
    doctor._CURRENT_CHECK_NAME = fn.__name__
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*args, **kwargs)
    return (dict(doctor._counts), buf.getvalue(),
            dict(doctor._check_outcomes))


@contextlib.contextmanager
def _fake_version(major, minor, micro):
    """Temporarily report a different interpreter version."""
    fake = namedtuple("FakeVersionInfo",
                      ["major", "minor", "micro",
                       "releaselevel", "serial"])
    old = sys.version_info
    sys.version_info = fake(major, minor, micro, "final", 0)
    try:
        yield
    finally:
        sys.version_info = old


class TestPythonVersionGate(unittest.TestCase):
    def setUp(self):
        self.doctor = _load_doctor()

    def test_darwin_312_passes_and_names_the_pin(self):
        with _fake_version(3, 12, 3):
            counts, out, _ = _run_check(
                self.doctor, self.doctor.check_python, platform="darwin")
        self.assertEqual(counts["FAIL"], 0)
        self.assertIn("[PASS] Python version — running 3.12.3", out)
        self.assertIn("Python 3.12", out)

    def test_darwin_311_fails_with_the_version_found(self):
        with _fake_version(3, 11, 9):
            counts, out, _ = _run_check(
                self.doctor, self.doctor.check_python, platform="darwin")
        self.assertEqual(counts["FAIL"], 1)
        self.assertIn("running 3.11.9", out)
        self.assertIn("pins Python 3.12", out)

    def test_darwin_310_fails_despite_passing_the_windows_rule(self):
        # 3.10 satisfies the old >= 3.10 rule — on macOS the pin
        # is 3.12, so it must NOT claim "works on any Python".
        with _fake_version(3, 10, 14):
            counts, out, _ = _run_check(
                self.doctor, self.doctor.check_python, platform="darwin")
        self.assertEqual(counts["FAIL"], 1)
        self.assertIn("running 3.10.14", out)

    def test_windows_rule_unchanged_311_passes_with_legacy_wording(self):
        with _fake_version(3, 11, 9):
            counts, out, _ = _run_check(
                self.doctor, self.doctor.check_python, platform="win32")
        self.assertEqual(counts["FAIL"], 0)
        self.assertIn("[PASS] Python version — running 3.11.9", out)
        self.assertNotIn("pin", out)

    def test_windows_rule_unchanged_39_fails_with_legacy_wording(self):
        with _fake_version(3, 9, 0):
            counts, out, _ = _run_check(
                self.doctor, self.doctor.check_python, platform="win32")
        self.assertEqual(counts["FAIL"], 1)
        self.assertIn("VYUK needs Python 3.10+", out)

    def test_linux_rule_unchanged(self):
        with _fake_version(3, 11, 9):
            counts, out, _ = _run_check(
                self.doctor, self.doctor.check_python, platform="linux")
        self.assertEqual(counts["FAIL"], 0)
        self.assertIn("[PASS] Python version — running 3.11.9", out)


class TestWindowsOnlyChecksDarwin(unittest.TestCase):
    def setUp(self):
        self.doctor = _load_doctor()

    def test_presence_darwin_is_not_applicable_not_a_failure(self):
        counts, out, outcomes = _run_check(
            self.doctor, self.doctor.check_presence, platform="darwin")
        self.assertEqual(counts["FAIL"], 0)
        self.assertEqual(outcomes.get("check_presence"), "PASS")
        self.assertIn("not applicable on macOS", out)
        self.assertIn("Presence", out)

    def test_presence_linux_wording_unchanged(self):
        # Non-darwin behaviour is byte-identical: on this Linux
        # box autostart reads as None -> "not Windows".
        counts, out, _ = _run_check(
            self.doctor, self.doctor.check_presence, platform="linux")
        self.assertEqual(counts["FAIL"], 0)
        self.assertIn("auto-start not Windows", out)

    def test_windows_only_import_failures_warn_on_darwin(self):
        classify = self.doctor._classify_import_error
        for name in ("win32api", "win32con", "winreg", "pywinauto",
                     "comtypes"):
            exc = ModuleNotFoundError(f"No module named '{name}'",
                                      name=name)
            self.assertEqual(classify(exc, platform="darwin"), "WARN",
                             name)
            # ... and still FAIL on Windows.
            self.assertEqual(classify(exc, platform="win32"), "FAIL",
                             name)

    def test_windll_reference_warns_on_darwin(self):
        exc = AttributeError(
            "module 'ctypes' has no attribute 'windll'")
        self.assertEqual(
            self.doctor._classify_import_error(exc, platform="darwin"),
            "WARN")
        self.assertEqual(
            self.doctor._classify_import_error(exc, platform="win32"),
            "FAIL")

    def test_third_party_dep_still_warns_on_darwin(self):
        exc = ModuleNotFoundError("No module named 'numpy'",
                                  name="numpy")
        self.assertEqual(
            self.doctor._classify_import_error(exc, platform="darwin"),
            "WARN")

    def test_real_chrome_darwin_never_fails(self):
        counts, out, _ = _run_check(
            self.doctor, self.doctor.check_real_chrome, platform="darwin")
        self.assertEqual(counts["FAIL"], 0)
        self.assertIn("Real Chrome (CDP)", out)

    def test_find_chrome_binary_darwin_uses_the_mac_path(self):
        # The darwin candidate is the .app bundle, not a Windows
        # .exe or a Linux /usr/bin path.
        found = self.doctor._find_chrome_binary(platform="darwin")
        self.assertTrue(found is None or "Google Chrome.app" in found
                        or "google-chrome" in found.lower()
                        or "chromium" in found.lower(),
                        found)

    def test_secrets_fix_text_darwin_has_no_windows_dpapi(self):
        # Force the none-plaintext backend, then compare the fix
        # line per platform. Restored afterwards.
        self.doctor._register_package()
        store = importlib.import_module(
            "voice_assistant.core.secrets_store")
        store.force_backend("none-plaintext")
        try:
            _, darwin_out, _ = _run_check(
                self.doctor, self.doctor.check_secrets_storage,
                platform="darwin")
            _, win_out, _ = _run_check(
                self.doctor, self.doctor.check_secrets_storage,
                platform="win32")
        finally:
            store.force_backend(None)
        self.assertIn("Secrets at rest", darwin_out)
        self.assertNotIn("Windows (DPAPI)", darwin_out)
        self.assertIn("Windows (DPAPI)", win_out)


class TestMacosPermissionsInventory(unittest.TestCase):
    def setUp(self):
        self.perms = _load_perms()

    def test_non_darwin_all_unknown_never_granted_or_denied(self):
        for plat in ("linux", "win32"):
            items = self.perms.permission_inventory(platform=plat)
            self.assertEqual(len(items), 3)
            self.assertEqual(
                [i["key"] for i in items],
                ["accessibility", "screen_recording", "microphone"])
            for item in items:
                self.assertEqual(item["state"], "unknown", item)
                self.assertIn("not macOS", item["detail"])
            states = {i["state"] for i in items}
            self.assertNotIn("granted", states)
            self.assertNotIn("denied", states)

    def test_default_platform_is_the_live_one(self):
        items = self.perms.permission_inventory()
        self.assertTrue(all(i["state"] == "unknown" for i in items))

    def test_darwin_frameworks_absent_is_unknown_with_a_reason(self):
        # On this Linux box the macOS frameworks do not exist, so
        # both ctypes probes fail to load — unknown, never a
        # guessed granted/denied.
        items = self.perms.permission_inventory(platform="darwin")
        by_key = {i["key"]: i for i in items}
        self.assertEqual(by_key["accessibility"]["state"], "unknown")
        self.assertIn("probe unavailable",
                      by_key["accessibility"]["detail"])
        self.assertEqual(by_key["screen_recording"]["state"], "unknown")
        self.assertIn("probe unavailable",
                      by_key["screen_recording"]["detail"])
        # Microphone has no probe at all: unknown + the pyobjc reason.
        self.assertEqual(by_key["microphone"]["state"], "unknown")
        self.assertIn("pyobjc", by_key["microphone"]["detail"])

    def test_probe_wiring_maps_booleans_to_states(self):
        # Fake the framework loader: Accessibility granted,
        # Screen Recording denied. Microphone must never be
        # probed at all — the fake raises if it is.
        def fake_load(key):
            if key == "accessibility":
                return (lambda: True, "")
            if key == "screen_recording":
                return (lambda: False, "")
            raise AssertionError(
                f"microphone must not be probed, got {key}")

        self.perms._load_probe = fake_load
        items = self.perms.permission_inventory(platform="darwin")
        by_key = {i["key"]: i for i in items}
        self.assertEqual(by_key["accessibility"]["state"], "granted")
        self.assertEqual(by_key["screen_recording"]["state"], "denied")
        self.assertEqual(by_key["microphone"]["state"], "unknown")
        self.assertIn("pyobjc", by_key["microphone"]["detail"])

    def test_probe_failure_is_unknown_never_a_denial(self):
        self.perms._load_probe = lambda key: (None, "boom")
        items = self.perms.permission_inventory(platform="darwin")
        self.assertTrue(all(i["state"] == "unknown" for i in items))

    def test_inventory_never_raises(self):
        def bad_load(key):
            raise RuntimeError("framework loader exploded")

        self.perms._load_probe = bad_load
        # _probe_bool catches loader failures via _load_probe's
        # own contract; a loader that raises outright must still
        # not escape permission_inventory.
        try:
            items = self.perms.permission_inventory(platform="darwin")
        except RuntimeError:
            self.fail("permission_inventory raised on a loader failure")
        self.assertEqual(len(items), 3)

    def test_no_prompting_api_in_the_module(self):
        # Phase 6 supersedes the Phase 1 blanket ban: the
        # prompting variants now exist in this module, but ONLY
        # in the first-use requesters (request_permission, behind
        # the ensure_permission gate) — permission_inventory()
        # itself, and the probes it reads, still never prompt.
        # The ban therefore moves from "nowhere in the module" to
        # "nowhere on the inventory path", pinned by source, and
        # the prompting names are pinned to live ONLY in their
        # requester functions.
        import inspect

        banned = ("AXIsProcessTrustedWithOptions",
                  "CGRequestScreenCaptureAccess",
                  "requestAccessForMediaType",
                  "objc_msgSend")
        inventory_path = (
            inspect.getsource(self.perms.permission_inventory)
            + inspect.getsource(self.perms._probe_bool)
            + inspect.getsource(self.perms._probe_microphone_pyobjc))
        for name in banned:
            self.assertNotIn(name, inventory_path, name)
        # The no-prompt preflight probes ARE the ones the
        # inventory path uses.
        src = _PERMS_PATH.read_text(encoding="utf-8")
        self.assertIn("AXIsProcessTrusted(", src)
        self.assertIn("CGPreflightScreenCaptureAccess", src)
        # And the prompting variants live only in the Phase 6
        # first-use requesters: no other function in the module
        # may name them. (The names also appear in explanatory
        # comments/docstrings, which is why this pins functions,
        # not raw file text.)
        requester_names = {
            "_request_accessibility_ctypes",
            "_request_screen_recording_ctypes",
            "_request_microphone_pyobjc",
        }
        for fname, fn in inspect.getmembers(
                self.perms, inspect.isfunction):
            if fname in requester_names:
                continue
            fn_src = inspect.getsource(fn)
            for name in banned:
                self.assertNotIn(name, fn_src, f"{fname}: {name}")


class TestCheckMacosPermissions(unittest.TestCase):
    def setUp(self):
        self.doctor = _load_doctor()

    def test_registered_in_checks_and_categories(self):
        names = [c.__name__ for c in self.doctor._CHECKS]
        self.assertIn("check_macos_permissions", names)
        self.assertEqual(
            self.doctor._CHECK_CATEGORIES["check_macos_permissions"],
            "permissions")
        self.assertEqual(set(self.doctor._CHECK_CATEGORIES), set(names))

    def test_darwin_never_fails_and_lists_all_three_grants(self):
        counts, out, outcomes = _run_check(
            self.doctor, self.doctor.check_macos_permissions,
            platform="darwin")
        self.assertEqual(counts["FAIL"], 0, out)
        self.assertEqual(outcomes.get("check_macos_permissions"), "WARN")
        for label in ("TCC grant — Accessibility",
                      "TCC grant — Screen Recording",
                      "TCC grant — Microphone"):
            self.assertIn(label, out)

    def test_non_darwin_reports_not_applicable(self):
        for plat in ("win32", "linux"):
            counts, out, outcomes = _run_check(
                self.doctor, self.doctor.check_macos_permissions,
                platform=plat)
            self.assertEqual(counts["FAIL"], 0)
            self.assertEqual(outcomes.get("check_macos_permissions"),
                             "PASS")
            self.assertIn(f"not applicable on {plat}", out)

    def test_unrunnable_inventory_is_warn_not_fail(self):
        self.doctor._register_package()
        perms = importlib.import_module(
            "voice_assistant.core.macos_permissions")
        orig = perms.permission_inventory
        try:
            def _boom(platform=None):
                raise RuntimeError("inventory exploded")

            perms.permission_inventory = _boom
            counts, out, outcomes = _run_check(
                self.doctor, self.doctor.check_macos_permissions,
                platform="darwin")
        finally:
            perms.permission_inventory = orig
        self.assertEqual(counts["FAIL"], 0, out)
        self.assertEqual(outcomes.get("check_macos_permissions"), "WARN")
        self.assertIn("could not run", out)


class _FakeStream:
    """A PortAudio input stream that opens but never delivers
    frames — the peak stays 0.0 (digital silence)."""

    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


class _FakeSoundDevice:
    """sounddevice stand-in: one input-capable device, the system
    default, that hears nothing."""

    class _Default:
        device = (0, 0)

    default = _Default()
    InputStream = _FakeStream

    @staticmethod
    def query_devices(kind=None):
        if kind == "input":
            return {"name": "Fake Mac Mic", "max_input_channels": 1}
        return [{"name": "Fake Mac Mic", "max_input_channels": 1,
                 "max_output_channels": 0}]


class TestDarwinRunZeroFalseFails(unittest.TestCase):
    """The platform-sensitive checks, run with platform='darwin',
    produce no FAIL that is caused merely by being on macOS."""

    def setUp(self):
        self.doctor = _load_doctor()

    def test_platform_sensitive_checks_have_zero_fails_on_darwin(self):
        checks = [self.doctor.check_python,
                  self.doctor.check_presence,
                  self.doctor.check_secrets_storage,
                  self.doctor.check_watchers,
                  self.doctor.check_real_chrome,
                  self.doctor.check_module_imports,
                  self.doctor.check_macos_permissions]
        failed = []
        for check in checks:
            _, _, outcomes = _run_check(
                self.doctor, check, platform="darwin")
            if outcomes.get(check.__name__) == "FAIL":
                failed.append(check.__name__)
        self.assertEqual(failed, [])

    def test_microphone_silence_on_darwin_is_warn_and_skips_deep_test(self):
        # Fake a Mac with a microphone that hears nothing: the
        # quick listen WARNS (silence), and the Windows-only deep
        # diagnosis must not run (no "Deep microphone test" line).
        saved = sys.modules.get("sounddevice")
        sys.modules["sounddevice"] = _FakeSoundDevice()
        try:
            counts, out, outcomes = _run_check(
                self.doctor, self.doctor.check_microphone,
                platform="darwin")
        finally:
            if saved is None:
                sys.modules.pop("sounddevice", None)
            else:
                sys.modules["sounddevice"] = saved
        self.assertEqual(counts["FAIL"], 0, out)
        self.assertIn("opens but delivers silence", out)
        self.assertNotIn("Deep microphone test", out)

    def test_all_previous_check_names_preserved_plus_new_check(self):
        names = [c.__name__ for c in self.doctor._CHECKS]
        for old in _PREVIOUS_CHECKS:
            self.assertIn(old, names, old)
        self.assertIn("check_macos_permissions", names)
        # M1 (F-1): a second new check landed on main since the
        # pin was written — check_price_table_freshness (BYOK
        # Phase 11). The pin is +2, not +1.
        self.assertIn("check_price_table_freshness", names)
        # M5: check_browser_host (native-messaging host
        # registration) joins the list. The pin is +3.
        self.assertIn("check_browser_host", names)
        self.assertEqual(len(names), len(_PREVIOUS_CHECKS) + 3)


if __name__ == "__main__":
    unittest.main()
