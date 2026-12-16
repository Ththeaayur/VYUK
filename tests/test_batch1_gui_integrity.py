import ast
import re
import unittest
from pathlib import Path

TREE = Path(__file__).resolve().parent.parent
GUI = TREE / "gui"


def _module_classes(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    classes = {}
    imports = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            classes[node.name] = node
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                imports[alias.asname or alias.name] = (
                    node.module.split(".")[-1], alias.name)
    return classes, imports


def _resolve(path, class_name, seen, order):
    key = (path.name, class_name)
    if key in seen:
        return
    seen.add(key)
    classes, imports = _module_classes(path)
    node = classes.get(class_name)
    if node is None:
        return
    order.append((path, node))
    for base in node.bases:
        if not isinstance(base, ast.Name):
            continue
        if base.id in classes:
            _resolve(path, base.id, seen, order)
        elif base.id in imports:
            module, original = imports[base.id]
            target = GUI / (module + ".py")
            if target.exists():
                _resolve(target, original, seen, order)


def _main_window_mro():
    order = []
    _resolve(GUI / "main_window.py", "MainWindow", set(), order)
    names = []
    for _path, node in order:
        if node.name not in names:
            names.append(node.name)
    return order, names


def _method_source(path, class_name, method_name):
    classes, _imports = _module_classes(path)
    node = classes[class_name]
    source = path.read_text(encoding="utf-8")
    for item in node.body:
        if isinstance(item, ast.FunctionDef) and item.name == method_name:
            return ast.get_source_segment(source, item) or ""
    return ""


class CloseTeardownChainTests(unittest.TestCase):
    def test_close_event_winner_chains_to_teardown(self):
        order, _names = _main_window_mro()
        owners = []
        for path, node in order:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) \
                        and item.name == "closeEvent":
                    owners.append((node.name, path))
        self.assertTrue(owners, "no closeEvent on MainWindow MRO")
        self.assertIn("MemoryWatchersMixin",
                      [name for name, _path in owners],
                      "watchers teardown missing from MainWindow MRO")
        if len(owners) > 1:
            winner_name, winner_path = owners[0]
            body = _method_source(winner_path, winner_name, "closeEvent")
            self.assertIn(
                "super().closeEvent(event)", body,
                "first closeEvent in the MRO must chain to the "
                "next one or the teardown it shadows never runs")
            self.assertLess(
                body.index("super().closeEvent(event)"),
                body.index("QApplication.quit()"),
                "teardown must run before the explicit quit")

    def test_shell_frame_precedes_watchers_in_mro(self):
        _order, names = _main_window_mro()
        self.assertIn("ShellFrameMixin", names)
        self.assertIn("MemoryWatchersMixin", names)
        self.assertLess(names.index("ShellFrameMixin"),
                        names.index("MemoryWatchersMixin"))


class GuiLatentBreakSourceTests(unittest.TestCase):
    def test_skills_chip_height_scales_with_font(self):
        src = (GUI / "skills_catalog_widget.py").read_text(
            encoding="utf-8")
        self.assertNotIn("chip_h = 18\n", src)
        self.assertIn("18 * self._font_scale", src)

    def test_verify_chat_width_runs_in_chat_mode(self):
        body = _method_source(GUI / "window_home_hud.py",
                              "HomeHudMixin", "_verify_chat_width")
        self.assertTrue(body)
        self.assertIn("chat_mode", body)
        self.assertIn("split.width() - split.handleWidth()", body)

    def test_mini_orb_failure_surfaces_and_unchecks(self):
        src = (GUI / "window_memory_presence.py").read_text(
            encoding="utf-8")
        self.assertIn("def _report_mini_orb_unavailable", src)
        self.assertIn("The mini orb could not start", src)
        body = _method_source(GUI / "window_memory_presence.py",
                              "MemoryPresenceMixin",
                              "_set_mini_orb_visible")
        self.assertIn("_report_mini_orb_unavailable", body)

    def test_page_and_card_builders_are_guarded(self):
        sidebar = (GUI / "window_shell_sidebar.py").read_text(
            encoding="utf-8")
        self.assertIn("def _build_page_safely", sidebar)
        self.assertEqual(sidebar.count("_build_page_safely("), 3)
        builders = re.findall(r'\(\d+, "[A-Za-z]+", "(_build_[a-z_]+_page)"\)',
                              sidebar)
        self.assertEqual(len(builders), 15)
        self.assertIn("def _build_chrome_safely", sidebar)
        self.assertEqual(sidebar.count("_build_chrome_safely("), 5)
        body = _method_source(GUI / "window_shell_sidebar.py",
                              "ShellSidebarMixin", "_build_ui")
        for builder in ("_build_titlebar", "_build_sidebar",
                        "_build_setup_banner",
                        "_build_docked_status_strip"):
            self.assertIn(builder, body)
            self.assertNotIn(f"addWidget(self.{builder}())", body)
        settings = (GUI / "window_settings.py").read_text(
            encoding="utf-8")
        self.assertIn("def _build_cards_safely", settings)
        self.assertGreaterEqual(settings.count("_build_cards_safely("), 18)


if __name__ == "__main__":
    unittest.main()
