"""P9 consistency sweep pins (UI master plan §8).

Every P9 migration is pinned here by source, so a later phase
cannot silently reintroduce a stock dialog, drop the Missed
surface, or unwire the mini orb — plus light offscreen tests
for the new HudDialog pickers (preamble declined = "", preamble
accepted + patched native getter = the chosen path; no real
dialog is ever shown).
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from PySide6.QtWidgets import QApplication
    QT_AVAILABLE = True
except Exception:  # noqa: BLE001 — the source pins still run
    QT_AVAILABLE = False


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def _gui_files():
    for path in sorted((ROOT / "gui").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        yield path


class TestPickersExist(unittest.TestCase):
    def test_pick_files_and_pick_folder_share_the_preamble(self):
        src = _read("gui/design_system/dialogs.py")
        for name in ("def pick_file(", "def pick_files(",
                     "def pick_folder(", "def _pick_preamble("):
            self.assertIn(name, src, name)
        # pick_file keeps its signature — initial= is an
        # optional extra, so every P8 caller still works.
        self.assertIn('save=False, eyebrow=None, initial="")', src)

    def test_colour_literals_are_tokens_not_literals(self):
        """P9: the two colour-literal guard failures were P8's
        pick_color default and P7's mini-orb grey triple — both
        had P1 tokens waiting (ACCENT, ORB_GREY_*), so they are
        token references now, not literals."""
        dlg = _read("gui/design_system/dialogs.py")
        self.assertIn("def pick_color(cls, parent, title, current=ACCENT",
                      dlg)
        self.assertNotIn("#35D6FF", dlg)
        self.assertNotIn("#35d6ff", dlg)
        orb = _read("gui/mini_orb.py")
        # Mini orb Wave 0 (V-01/V-07): the mini resolves its
        # palette — including the private grey triple — through
        # the one shared source orb_triple(), so there is no
        # QColor(ORB_GREY_*) reference left to pin and, as before,
        # no grey literal either.
        self.assertIn('_orb_triple(None, "PRIVATE")', orb)
        self.assertNotIn("#A8A8A8", orb)
        self.assertNotIn("#8C8C8C", orb)
        self.assertNotIn("#6E6E6E", orb)

    def test_no_stock_dialog_calls_outside_the_wrapper(self):
        """The sanctioned wrapper (dialogs.py) is the only
        place a native dialog is ever invoked. A docstring
        word is fine; a call is not."""
        for path in _gui_files():
            src = path.read_text(encoding="utf-8")
            rel = str(path.relative_to(ROOT))
            self.assertNotIn("QMessageBox", src, rel)
            self.assertNotIn("QInputDialog", src, rel)
            self.assertNotIn("QColorDialog.getColor", src, rel)
            self.assertNotIn("QColorDialog(", src, rel)
            if "QFileDialog" in src:
                self.assertEqual(
                    "gui/design_system/dialogs.py", rel,
                    f"QFileDialog outside the wrapper: {rel}")
                for call in ("QFileDialog.getSaveFileName(",
                             "QFileDialog.getOpenFileName(",
                             "QFileDialog.getOpenFileNames(",
                             "QFileDialog.getExistingDirectory("):
                    self.assertIn(call, src, call)


class TestConfirmMigrations(unittest.TestCase):
    def test_three_confirms_are_in_theme(self):
        for rel in ("gui/window_brain_services.py",
                    "gui/window_pages_memory.py",
                    "gui/window_pages_views.py"):
            src = _read(rel)
            self.assertIn("HudDialog.confirm", src, rel)
            self.assertNotIn("QMessageBox", src, rel)
        self.assertIn("will replace",
                      _read("gui/window_brain_services.py"))

    def test_colour_picker_is_in_theme(self):
        src = _read("gui/window_settings_appearance.py")
        self.assertIn("HudDialog.pick_color", src)
        self.assertNotIn("QColorDialog", src)

    def test_voice_pin_is_one_prompt_confirm(self):
        src = _read("gui/window_settings_groups.py")
        self.assertIn("HudDialog.prompt_confirm", src)
        self.assertNotIn("QInputDialog", src)
        self.assertNotIn("QColorDialog", src)
        # The validator matches core/voice_pin.set_voice_pin
        # exactly: digits only, 4–8 long.
        self.assertIn("def _pin_ok(value):", src)
        self.assertIn("normalize_pin_digits(value)", src)
        self.assertIn("4 <= len(digits) <= 8", src)

    def test_file_pickers_migrated_everywhere(self):
        # Every former QFileDialog call site now goes through
        # a HudDialog picker; the onboarding helper keeps its
        # name/signature (tests patch _pick_folder).
        sites = {
            "gui/doctor_page.py": "HudDialog.pick_file",
            "gui/onboarding_pages.py": "HudDialog.pick_folder",
            "gui/window_brain_services.py": "HudDialog.pick_file",
            "gui/window_pages_memory.py": "HudDialog.pick_folder",
            "gui/window_pages_views.py": "HudDialog.pick_files",
            "gui/window_settings_privacy.py": "HudDialog.pick_file",
            "gui/window_shell_activity.py": "HudDialog.pick_file",
            "gui/window_shell_assistant.py": "HudDialog.pick_files",
            "gui/window_shell_memoryio.py": "HudDialog.pick_file",
            "gui/window_shell_settingsio.py": "HudDialog.pick_file",
            "gui/window_trust.py": "HudDialog.pick_file",
            "gui/window_pages_system.py": "HudDialog.pick_file",
        }
        for rel, picker in sites.items():
            self.assertIn(picker, _read(rel), rel)
        self.assertIn("HudDialog.pick_folder",
                      _read("gui/window_pages_system.py"))
        self.assertIn("def _pick_folder(parent)",
                      _read("gui/onboarding_pages.py"))


class TestMissedSurface(unittest.TestCase):
    def test_missed_button_in_the_pending_row(self):
        src = _read("gui/window_pages_activity.py")
        self.assertIn("_activity_missed_btn = QPushButton(", src)
        self.assertIn('"Review missed approvals")', src)
        self.assertIn("self._review_missed_approvals)", src)

    def test_missed_count_refreshes_with_the_other_queues(self):
        src = _read("gui/window_memory_activity.py")
        self.assertIn("missed_approvals_count()", src)
        self.assertIn("_activity_missed_btn", src)
        self.assertIn("_missed_btn]", src)
        self.assertIn("def _review_missed_approvals(self):", src)
        self.assertIn("present_missed_approvals_dialog(self)", src)
        # Every kind has a resolve path: approval / question /
        # reconcile re-present, recovery abandons, plan clears.
        for name in ("def _reask_missed(", "def _deny_missed(",
                     "def _end_missed_task("):
            self.assertIn(name, src, name)
        self.assertIn("resolve_pending_answer(", src)
        self.assertIn("resolve_reconcile_answer(", src)
        self.assertIn("abandon_recovery_offer(", src)


class TestMiniOrbWiring(unittest.TestCase):
    def test_degrade_listener_registered_from_presence(self):
        src = _read("gui/window_memory_presence.py")
        self.assertIn("def _register_orb_degrade_listeners(self):", src)
        self.assertIn("add_degrade_listener(", src)
        self.assertIn("def _push_orb_degrade_level(self, level):", src)
        self.assertIn("mini.set_degrade_level(level)", src)
        self.assertIn("field.set_degrade_level(level)", src)
        self.assertIn("findChildren(HudBackdrop)", src)
        self.assertIn("def _sync_mini_orb_presentation(self):", src)
        self.assertIn("def _forward_to_mini_orb(self, method, value):",
                      src)
        self.assertIn("self._register_orb_degrade_listeners()",
                      src)

    def test_presentation_forwards_at_all_four_sites(self):
        self.assertIn('_forward_to_mini_orb("set_muted", muted)',
                      _read("gui/window_session_connection.py"))
        hud = _read("gui/window_home_hud.py")
        self.assertIn('_forward_to_mini_orb("set_private_mode", private)',
                      hud)
        self.assertIn('_forward_to_mini_orb(\n                "set_reduced_motion", profile.name == "Minimal")',
                      hud)
        self.assertIn('_forward_to_mini_orb(\n                    "set_reduced_motion", self._motion_reduced())',
                      _read("gui/window_settings_appearance.py"))

    def test_phasec_close_guard_is_stoppable(self):
        src = _read("tests/test_commanddeck_phaseC.py")
        self.assertNotIn("QTimer.singleShot(3000", src)
        self.assertIn("def tearDown(self):", src)
        self.assertIn("guard.stop()", src)
        self.assertIn("self._close_guard = QTimer()", src)


class TestEarlierP9Items(unittest.TestCase):
    def test_boot_toggle_and_spec_registration(self):
        self.assertIn("show_boot",
                      _read("core/config_spec.py"))
        voice = _read("gui/window_settings_voice.py")
        self.assertIn("chk_boot_screen", voice)
        self.assertIn("Show the boot screen", voice)
        self.assertIn("_on_boot_toggled",
                      _read("gui/window_settings_appearance.py"))

    def test_changelog_mounted_and_devices_moved(self):
        adv = _read("gui/window_settings_advcards.py")
        self.assertIn("ChangelogWidget(", adv)
        self.assertIn("DevicesPage", adv)
        # The mounted DevicesPage's ContextDrawer title
        # ("Device") is a sectionTitle by the drawer's own
        # convention, so the P6 census counts it as the 44th
        # Settings title — pinned here, not accidental.
        self.assertIn('ContextDrawer(self, title="Device")',
                      _read("gui/window_pages_p5.py"))

    def test_hud_pin_exemption_and_noop_pass_gone(self):
        hud = _read("gui/window_home_hud.py")
        self.assertIn("_chat_mode", hud)
        self.assertNotIn("_settings_group_headers",
                         _read("gui/window_settings_appearance.py"))


@unittest.skipUnless(QT_AVAILABLE, "PySide6 + QApplication required")
class TestPickerBehaviour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_preamble_declined_means_empty(self):
        from gui.design_system.dialogs import HudDialog
        with mock.patch.object(
                HudDialog, "_pick_preamble",
                lambda *a, **k: False):
            self.assertEqual(
                "", HudDialog.pick_file(None, "T", "pick one"))
            self.assertEqual(
                [], HudDialog.pick_files(None, "T", "pick some"))
            self.assertEqual(
                "", HudDialog.pick_folder(None, "T", "pick one"))

    def test_preamble_accepted_returns_the_native_choice(self):
        from gui.design_system import dialogs as dlg
        HudDialog = dlg.HudDialog
        with mock.patch.object(
                HudDialog, "_pick_preamble",
                lambda *a, **k: True), \
            mock.patch.object(
                dlg.QFileDialog, "getOpenFileName",
                return_value=("/tmp/x.txt", "")), \
            mock.patch.object(
                dlg.QFileDialog, "getSaveFileName",
                return_value=("/tmp/y.txt", "")), \
            mock.patch.object(
                dlg.QFileDialog, "getOpenFileNames",
                return_value=(["/tmp/a", "/tmp/b"], "")), \
            mock.patch.object(
                dlg.QFileDialog, "getExistingDirectory",
                return_value="/tmp/d"):
            self.assertEqual(
                "/tmp/x.txt",
                HudDialog.pick_file(None, "T", "pick one"))
            self.assertEqual(
                "/tmp/y.txt",
                HudDialog.pick_file(None, "T", "pick one", save=True))
            self.assertEqual(
                ["/tmp/a", "/tmp/b"],
                HudDialog.pick_files(None, "T", "pick some"))
            self.assertEqual(
                "/tmp/d",
                HudDialog.pick_folder(None, "T", "pick one"))

    def test_native_failure_means_empty(self):
        from gui.design_system import dialogs as dlg
        HudDialog = dlg.HudDialog
        with mock.patch.object(
                HudDialog, "_pick_preamble",
                lambda *a, **k: True), \
            mock.patch.object(
                dlg.QFileDialog, "getOpenFileName",
                side_effect=RuntimeError("no dialog")):
            self.assertEqual(
                "", HudDialog.pick_file(None, "T", "pick one"))


if __name__ == "__main__":
    unittest.main()
