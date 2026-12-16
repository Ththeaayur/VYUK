"""GAPS-30 (D-V8): packaging drift check, in-tree.

The drift check used to live only outside the tree
(~/workspace/code-lab/check_packaging.py): hiddenimports in
installer/vyuk.spec must cover every module the frozen app
can reach ONLY through a dynamic import, and
core/catalogue_snapshot.py must equal the live GROUP_MEMBERS
in core/catalogue_groups_data.py. This module ports that
derivation into the tree so the SUITE enforces it too.

Two checks:
1. hiddenimports coverage: re-derives every module reachable
   only via a dynamic import (importlib.import_module with a
   string, __import__ with a variable/f-string, or a loader
   helper called with string literals) and fails if the spec's
   hiddenimports does not cover all of them — and fails on
   DEAD entries too (derived == spec exactly: over-inclusion
   was how the dead sqlcipher3 / pysqlcipher3 entries
   survived, with no load site anywhere).
2. snapshot freshness: the catalogue snapshot must equal the
   live GROUP_MEMBERS (the snapshot is the fallback only;
   drift makes the fallback lie).

derive_dynamic_imports(tree_root) and
spec_hiddenimports(spec_path) take their inputs as arguments
so the batch prover can re-run the same shapes against any
tree (e.g. a pristine backup) without the test harness.
Stdlib only.
"""

import ast
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TREE_ROOT = Path(__file__).resolve().parent.parent
SPEC = TREE_ROOT / "installer" / "vyuk.spec"

# Static-name dynamic imports whose target is not a real module
# name in the frozen namespace (stdlib, always bundled).
STD_LIB_EXCLUDE = {"os", "math", "sys", "json", "time"}

# Third-party packages loaded only through dynamic forms. They are
# optional (every call site falls back when they are missing), so
# a build without them installed only warns — but listing them
# documents the dependency and bundles them when present.
# (GAPS-30, D-V8: sqlcipher3 / pysqlcipher3 were removed here —
# no load site exists; only the historical leaf name
# bz6_sqlcipher_v572 in a test and an evidence cell in
# core/business_funnel_wiring.py mention them.)
OPTIONAL_THIRD_PARTY = {
    "diskcache",  # resilience_swaps
    "superqt",  # gui/superqt_widgets probe
    "pywinctl", "pymonctl",  # B-D1 (2026-11-09): window control —
    # core/desktop/pywinctl_wrapper.py lazy-imports both; optional
    # (every call site degrades to engine_unavailable when missing)
    "keyring",  # Wave 2 Track A (Phase 11, 11-7; Q-01):
    # core/desktop/keyring_store.py lazy-imports it; optional
    # (every call site degrades to the envelope fallback when
    # missing — but the frozen build must carry it, or every
    # BYOK key save silently falls back to the envelope)
}

# Third-party packages deliberately NOT in the spec's hiddenimports
# (Tier 0, 2026-12-03): "whenever" and "aiohappyeyeballs" are
# dynamic-optional loads with stdlib fallbacks that the workflow
# never installs, so listing them only produced "Hidden import not
# found" freeze noise. They stay in the derived set (via
# _load_optional literals in resilience_swaps); the equality test
# subtracts this set so the exclusion is explicit, not silent drift.
SPEC_EXCLUDED_OPTIONAL = {"whenever", "aiohappyeyeballs"}

# Modules the derivation finds that a Windows frozen build can
# never load (Mac catch-up M6, F-10): the pyobjc framework
# modules plus the darwin-only permissions module. Every load
# site is darwin-gated — Quartz/AppKit/ApplicationServices/
# CoreFoundation/AVFoundation are import_module'd only inside
# core/platform/_macos_native.py, _macos_hotkeys.py and
# core/macos_permissions.py (constructed only by the Mac
# backend), CoreAudio's loader raises unless sys.platform is
# "darwin", and doctor.py's macos_permissions import runs only
# after its darwin check returns early off darwin. The Windows
# spec correctly omits them, and the Mac spec pins them via its
# own rule (tests/test_mac_phase7_spec.py: derived - drops +
# {objc, Foundation}). The derivation itself is platform-blind
# (it scans every file), so the Windows equality test subtracts
# this set — the failure it produced on main was a derivation
# defect, not a real Windows packaging gap: no Windows frozen
# build ever executes these imports.
DARWIN_ONLY_HIDDENIMPORTS = {
    "AVFoundation",
    "AppKit",
    "ApplicationServices",
    "CoreAudio",
    "CoreFoundation",
    "Quartz",
    "voice_assistant.core.macos_permissions",
}


def _package_for(path: Path, tree_root: Path) -> str:
    """Source file -> frozen package prefix (voice_assistant.*)."""
    rel = path.relative_to(tree_root)
    parts = rel.parts[:-1]
    if not parts:
        return "voice_assistant"
    return "voice_assistant." + ".".join(parts)


def _canonical(name: str) -> str:
    """Normalize a dynamically-imported name to frozen form."""
    if name.startswith("voice_assistant."):
        return name
    if name.startswith("core."):
        return "voice_assistant." + name
    if name.startswith("gui."):
        return "voice_assistant." + name
    return name


def _collect_call_literals(tree: ast.AST, func_name: str) -> set[str]:
    """String literals passed to calls of func_name anywhere."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            fname = f.attr if isinstance(f, ast.Attribute) else (
                f.id if isinstance(f, ast.Name) else "")
            if fname == func_name and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(
                        arg.value, str):
                    out.add(arg.value)
    return out


def derive_dynamic_imports(tree_root) -> set[str]:
    """Every module name reachable only via a dynamic import."""
    tree_root = Path(tree_root)
    found: set[str] = set()
    sources = [tree_root / "main.py", tree_root / "doctor.py"]
    sources += sorted((tree_root / "core").rglob("*.py"))
    sources += sorted((tree_root / "gui").rglob("*.py"))
    for path in sources:
        if not path.exists():
            continue
        try:
            parsed = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        pkg = _package_for(path, tree_root)
        # 1. import_module/__import__ with a plain string literal.
        for node in ast.walk(parsed):
            if isinstance(node, ast.Call):
                f = node.func
                fname = f.attr if isinstance(f, ast.Attribute) else (
                    f.id if isinstance(f, ast.Name) else "")
                if fname in ("import_module", "__import__") and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant) and isinstance(
                            arg.value, str):
                        name = arg.value
                        if name.startswith("."):
                            found.add(pkg + name)
                        elif name not in STD_LIB_EXCLUDE:
                            found.add(_canonical(name))
        # 2. __import__ over a for-loop tuple of string literals
        #    (tools_handlers pack loops).
        for node in ast.walk(parsed):
            if isinstance(node, ast.For) and isinstance(node.iter,
                                                        ast.Tuple):
                try:
                    vals = [ast.literal_eval(e)
                            for e in node.iter.elts]
                except Exception:
                    continue
                if not vals or not all(isinstance(v, str)
                                       for v in vals):
                    continue
                body = ast.dump(node)
                if "__import__" in body and "module_name" in body:
                    for v in vals:
                        found.add(f"{pkg}.{v}")
        # 3. Loader helpers called with string literals.
        for lit in _collect_call_literals(parsed, "_load_rl"):
            found.add(f"voice_assistant.core.resilience.{lit}")
        for lit in _collect_call_literals(parsed, "_load_optional"):
            found.add(lit)
        # 4. resilience_gate path forms.
        for node in ast.walk(parsed):
            if isinstance(node, ast.For) and isinstance(node.iter,
                                                        ast.Tuple):
                try:
                    vals = [ast.literal_eval(e)
                            for e in node.iter.elts]
                except Exception:
                    continue
                if vals and all(isinstance(v, str) for v in vals) \
                        and "resilience_status" in ast.dump(node):
                    found.add("voice_assistant.gui.resilience_status")
        # 5. doctor's _MODULES list feeding import_module(f"...{mod}").
        for node in ast.walk(parsed):
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "_MODULES"
                    for t in node.targets):
                try:
                    mods = ast.literal_eval(node.value)
                except Exception:
                    continue
                if isinstance(mods, list):
                    for m in mods:
                        found.add(f"voice_assistant.{m}")
        # 6. The GUI facade's _EXPORTS table (core/gui_facade.py):
        #    __getattr__ resolves each name with
        #    importlib.import_module(rel, __package__), so every
        #    target module is reachable ONLY dynamically. A rel
        #    starting with "." is relative to voice_assistant.core;
        #    a bare "core.X" spelling canonicalises the same way.
        #    Run #23's launch failure was first_run_asks missing
        #    from hiddenimports for exactly this reason.
        if path.name == "gui_facade.py":
            for node in ast.walk(parsed):
                if isinstance(node, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "_EXPORTS"
                        for t in node.targets):
                    try:
                        exports = ast.literal_eval(node.value)
                    except Exception:
                        continue
                    if isinstance(exports, dict):
                        for _name, (rel, _attr) in exports.items():
                            if not rel:
                                found.add("voice_assistant.core")
                            elif rel.startswith("."):
                                found.add("voice_assistant.core" + rel)
                            else:
                                found.add(_canonical(rel))
        for node in ast.walk(parsed):
            if not isinstance(node, ast.Call):
                continue
            values = [kw.value for kw in node.keywords
                      if kw.arg == "module"]
            f = node.func
            fname = f.attr if isinstance(f, ast.Attribute) else (
                f.id if isinstance(f, ast.Name) else "")
            if fname in ("_lazy_handler", "lazy_handler") and node.args:
                values.append(node.args[0])
            for value in values:
                name = None
                if isinstance(value, ast.Constant) and isinstance(
                        value.value, str):
                    name = value.value
                elif isinstance(value, ast.JoinedStr):
                    parts = []
                    for piece in value.values:
                        if isinstance(piece, ast.Constant) and \
                                isinstance(piece.value, str):
                            parts.append(piece.value)
                        elif isinstance(piece, ast.FormattedValue) \
                                and isinstance(piece.value, ast.Name) \
                                and piece.value.id in (
                                    "_pkg", "__package__"):
                            parts.append(pkg)
                        else:
                            parts = None
                            break
                    if parts is not None:
                        name = "".join(parts)
                if name:
                    found.add(_canonical(name))
        if path.parent.name == "design_system" \
                and path.name == "__init__.py":
            for node in ast.walk(parsed):
                if isinstance(node, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "_LAZY"
                        for t in node.targets):
                    try:
                        lazy = ast.literal_eval(node.value)
                    except Exception:
                        continue
                    if isinstance(lazy, dict):
                        for target in lazy.values():
                            found.add(
                                "voice_assistant.gui.design_system."
                                + target)
    # 7. Optional third-party dynamic loads (pin the full known
    #    set so a future refactor that moves the literal out of
    #    a call cannot silently drop one).
    found |= OPTIONAL_THIRD_PARTY
    return {n for n in found if n and all(
        part.isidentifier() for part in n.split("."))}


def spec_hiddenimports(spec_path) -> set[str]:
    """hiddenimports list parsed from installer/vyuk.spec."""
    parsed = ast.parse(Path(spec_path).read_text(encoding="utf-8"))
    for node in ast.walk(parsed):
        if isinstance(node, ast.Call):
            fname = node.func.id if isinstance(node.func, ast.Name) \
                else ""
            if fname == "Analysis":
                for kw in node.keywords:
                    if kw.arg == "hiddenimports" and isinstance(
                            kw.value, ast.List):
                        return {e.value for e in kw.value.elts
                                if isinstance(e, ast.Constant)}
    raise AssertionError(f"hiddenimports= not found in {spec_path}")


def _group_members(path: Path) -> dict:
    parsed = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(parsed):
        target = getattr(node, "target", None)
        if target is None and isinstance(node, ast.Assign) \
                and len(node.targets) == 1:
            target = node.targets[0]
        if target is not None and getattr(target, "id", "") == \
                "GROUP_MEMBERS" and node.value is not None:
            found = ast.literal_eval(node.value)
            if isinstance(found, dict):
                return {k: tuple(v) for k, v in found.items()}
    raise AssertionError(f"GROUP_MEMBERS not found in {path}")


def live_groups(tree_root) -> dict:
    return _group_members(
        Path(tree_root) / "core" / "catalogue_groups_data.py")


def snapshot_groups(tree_root) -> dict:
    return _group_members(
        Path(tree_root) / "core" / "catalogue_snapshot.py")


class PackagingDriftTests(unittest.TestCase):
    def test_hiddenimports_match_derived_exactly(self):
        derived = (derive_dynamic_imports(TREE_ROOT)
                   - SPEC_EXCLUDED_OPTIONAL - DARWIN_ONLY_HIDDENIMPORTS)
        have = spec_hiddenimports(SPEC)
        self.assertEqual(derived, have,
                         f"missing from spec: "
                         f"{sorted(derived - have)}; dead in spec: "
                         f"{sorted(have - derived)}")

    def test_no_dead_sqlcipher_entries(self):
        have = spec_hiddenimports(SPEC)
        self.assertNotIn("sqlcipher3", have)
        self.assertNotIn("pysqlcipher3", have)
        self.assertNotIn("sqlcipher3", OPTIONAL_THIRD_PARTY)
        self.assertNotIn("pysqlcipher3", OPTIONAL_THIRD_PARTY)

    def test_catalogue_snapshot_fresh(self):
        self.assertEqual(live_groups(TREE_ROOT),
                         snapshot_groups(TREE_ROOT),
                         "regenerate with gen_catalogue_snapshot.py")


def spec_datas_paths(spec_path) -> list[str]:
    """Every source path the spec's datas list can bundle, as
    '/'-joined path components. Collected from the spec AST:
    every os.path.join() call's string-constant arguments, plus
    every string constant inside the Analysis(datas=...)
    expression. Both shapes matter: the literal datas list
    uses joins (os.path.join(TREE_DIR, "gui", "assets")), and
    _slim_assets_datas() builds its entries from joins too
    (os.path.join(assets_dir, "whisper")). A variable first
    argument (TREE_DIR, assets_dir) contributes no component —
    only the literal components are checked, which is exactly
    the part a spec edit can change. `a.scripts` (the
    PyInstaller Analysis attribute, not a datas source) is an
    Attribute node, not a join call, so it is never collected.
    """
    parsed = ast.parse(Path(spec_path).read_text(encoding="utf-8"))
    paths: list[str] = []
    for node in ast.walk(parsed):
        if isinstance(node, ast.Call):
            func = node.func
            if (isinstance(func, ast.Attribute)
                    and func.attr == "join"
                    and isinstance(func.value, ast.Attribute)
                    and func.value.attr == "path"
                    and isinstance(func.value.value, ast.Name)
                    and func.value.value.id == "os"):
                parts = [a.value for a in node.args
                         if isinstance(a, ast.Constant)
                         and isinstance(a.value, str)]
                if parts:
                    paths.append("/".join(parts))
        if isinstance(node, ast.Call) and isinstance(
                node.func, ast.Name) and node.func.id == "Analysis":
            for kw in node.keywords:
                if kw.arg == "datas":
                    for sub in ast.walk(kw.value):
                        if isinstance(sub, ast.Constant) and \
                                isinstance(sub.value, str):
                            paths.append(sub.value)
    return paths


def spec_datas_bundles_scripts(paths) -> list[str]:
    """The datas paths (per spec_datas_paths) that would bundle
    scripts/ into the frozen app — i.e. ship
    scripts/mark_internal_install.py, breaking the internal
    cohort's owner-only-by-distribution property (Phase 2
    internal note, Limits)."""
    bad = []
    for path in paths:
        first = path.replace("\\", "/").split("/")[0]
        if first == "scripts":
            bad.append(path)
    return bad


class SpecDatasScriptsTests(unittest.TestCase):
    """Updates Phase 3 (5c): the installer spec's datas list
    must never bundle scripts/ — scripts/mark_internal_install.py
    is owner-only by distribution, and a spec change adding it
    would silently promote any install to the internal cohort
    path. This is the guard the Phase 2 internal note named as
    missing."""

    def test_datas_excludes_scripts(self):
        paths = spec_datas_paths(SPEC)
        self.assertTrue(paths, "no datas paths parsed from the spec")
        self.assertEqual(
            spec_datas_bundles_scripts(paths), [],
            "installer/vyuk.spec datas must not bundle scripts/ "
            "(mark_internal_install.py is owner-only by "
            "distribution)")

    def test_guard_fires_when_scripts_is_added(self):
        # Prove the guard is live, not vacuous: a spec with a
        # scripts/ datas entry must be caught.
        import os
        import tempfile
        text = SPEC.read_text(encoding="utf-8")
        mutated = text.replace(
            '(os.path.join(TREE_DIR, "browser_extension"),',
            '(os.path.join(TREE_DIR, "scripts"),', 1)
        self.assertNotEqual(mutated, text,
                            "mutation anchor not found in the spec")
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "vyuk.spec"
            probe.write_text(mutated, encoding="utf-8")
            bad = spec_datas_bundles_scripts(
                spec_datas_paths(probe))
            self.assertEqual(sorted(set(bad)), ["scripts"],
                             "the guard must flag a scripts/ datas "
                             "entry")


class FrozenAssetLayoutTests(unittest.TestCase):
    """Run #24 (2026-12-07): the frozen app crashed at the
    titlebar with UnknownIconError 'minus' — the Phosphor
    manifest and SVGs ARE bundled (spec datas gui/assets), but
    both manifest lookups resolved them through
    Path(__file__) only. In source that lands on
    <repo>/gui/assets; in the frozen onedir build __file__ is
    <_MEIPASS>/voice_assistant/gui/icons.py, so both lookups
    asked for <_MEIPASS>/voice_assistant/gui/assets — which
    does not exist — and 'minus' fell through to the two-name
    template table. The fix is the frozen-aware branch both
    lookups now share with gui/style.py and gui/sounds.py
    (_MEIPASS/gui/assets when frozen, __file__-relative in
    source). These tests simulate the frozen layout in a temp
    dir — the real manifest + SVGs copied to
    <tmp>/gui/assets/icons/phosphor/ — and prove both lookups
    resolve every bundled icon there, without importing Qt
    (PySide6 is not installed on the Linux gate machine, so the
    functions are exec'd from source with a fake frozen
    __file__)."""

    def _exec_function(self, rel_path, func_name, fake_file):
        src = (TREE_ROOT / rel_path).read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in tree.body:
            if (isinstance(node, ast.FunctionDef)
                    and node.name == func_name):
                namespace = {"__file__": fake_file}
                exec(compile(ast.Module(body=[node], type_ignores=[]),
                             str(TREE_ROOT / rel_path), "exec"),
                     namespace)
                return namespace[func_name]
        raise AssertionError(f"{func_name} not found in {rel_path}")

    def _frozen_layout(self, tmp):
        src = TREE_ROOT / "gui" / "assets" / "icons" / "phosphor"
        dst = Path(tmp) / "gui" / "assets" / "icons" / "phosphor"
        shutil.copytree(src, dst)
        return Path(tmp)

    def test_icon_manifest_resolves_under_frozen_layout(self):
        manifest = json.loads(
            (TREE_ROOT / "gui" / "assets" / "icons" / "phosphor"
             / "manifest.json").read_text(encoding="utf-8"))
        entry_names = [e.get("name") for e in manifest["entries"]]
        self.assertIn("minus", entry_names)
        with tempfile.TemporaryDirectory() as tmp:
            meipass = self._frozen_layout(tmp)
            old = getattr(sys, "_MEIPASS", None)
            try:
                sys._MEIPASS = str(meipass)
                shipped = self._exec_function(
                    "core/w9_wiring.py", "_shipped_manifest_path",
                    str(meipass / "voice_assistant" / "core"
                        / "w9_wiring.py"))
                path = shipped()
                self.assertTrue(path.is_file(),
                                f"w9 manifest missing at {path}")
                bundled = self._exec_function(
                    "gui/icons.py", "_bundled_svg_path",
                    str(meipass / "voice_assistant" / "gui"
                        / "icons.py"))
                for name in entry_names:
                    resolved = bundled(name)
                    self.assertIsNotNone(
                        resolved, f"{name!r} unresolved in frozen layout")
                    self.assertTrue(
                        resolved.is_file(),
                        f"{name!r} resolved to missing {resolved}")
            finally:
                if old is None:
                    delattr(sys, "_MEIPASS")
                else:
                    sys._MEIPASS = old
            # Source layout still works with no _MEIPASS set.
            self.assertFalse(hasattr(sys, "_MEIPASS"))
            bundled = self._exec_function(
                "gui/icons.py", "_bundled_svg_path",
                str(TREE_ROOT / "gui" / "icons.py"))
            self.assertTrue(bundled("minus").is_file())

    def test_all_make_icon_names_covered(self):
        manifest = json.loads(
            (TREE_ROOT / "gui" / "assets" / "icons" / "phosphor"
             / "manifest.json").read_text(encoding="utf-8"))
        names = {e.get("name") for e in manifest["entries"]}
        icons_src = (TREE_ROOT / "gui" / "icons.py").read_text(
            encoding="utf-8")
        templates = set(re.findall(r'^\s*"([a-z_]+)":\s*\'<path',
                                   icons_src, re.M))
        covered = names | templates
        called = {}
        for pattern in ("gui/*.py", "core/*.py"):
            for path in sorted(TREE_ROOT.glob(pattern)):
                src = path.read_text(encoding="utf-8",
                                     errors="ignore")
                for match in re.finditer(
                        r'make_icon(?:_filled)?\(\s*["\']'
                        r'([A-Za-z0-9_\-]+)["\']', src):
                    called.setdefault(match.group(1), []).append(
                        str(path.relative_to(TREE_ROOT)))
        for path in (TREE_ROOT / "main.py",):
            src = path.read_text(encoding="utf-8", errors="ignore")
            for match in re.finditer(
                    r'make_icon(?:_filled)?\(\s*["\']([A-Za-z0-9_\-]+)'
                    r'["\']', src):
                called.setdefault(match.group(1), []).append("main.py")
        missing = {n: locs for n, locs in called.items()
                   if n not in covered
                   and n.replace("_", "-") not in covered}
        self.assertEqual(missing, {},
                         "make_icon names in neither the bundled "
                         "manifest nor the template table")

    def test_spec_bundles_gui_assets(self):
        spec = SPEC.read_text(encoding="utf-8")
        self.assertIn('os.path.join(TREE_DIR, "gui", "assets")',
                      spec, "spec must bundle the gui/assets source tree")
        self.assertIn('os.path.join("gui", "assets")', spec,
                      "spec must stage gui/assets at _internal/gui/"
                      "assets in the frozen app (the path the "
                      "frozen-aware asset resolvers read)")

    def test_chatbits_assets_dir_frozen_aware(self):
        src = (TREE_ROOT / "gui" / "window_widgets_chatbits.py"
               ).read_text(encoding="utf-8")
        tree = ast.parse(src)
        stmts = [n for n in tree.body
                 if "_ASSETS" in ast.get_source_segment(src, n)]
        self.assertTrue(stmts, "no _ASSETS statements found")
        code = "\n".join(ast.get_source_segment(src, n)
                         for n in stmts)
        with tempfile.TemporaryDirectory() as tmp:
            meipass = Path(tmp)
            namespace = {
                "__file__": str(meipass / "voice_assistant" / "gui"
                                / "window_widgets_chatbits.py"),
                "Path": Path, "sys": sys,
            }
            old = getattr(sys, "_MEIPASS", None)
            try:
                sys._MEIPASS = str(meipass)
                exec(compile(code, "chatbits-assets", "exec"),
                     namespace)
                self.assertEqual(namespace["_ASSETS"],
                                 meipass / "gui" / "assets")
            finally:
                if old is None:
                    delattr(sys, "_MEIPASS")
                else:
                    sys._MEIPASS = old


class RuntimeDataFilesTests(unittest.TestCase):
    def test_core_json_and_root_data_files_are_bundled(self):
        wanted = {
            path.relative_to(TREE_ROOT).as_posix()
            for path in (TREE_ROOT / "core").rglob("*.json")
        }
        wanted |= {
            "routine_templates.json",
            "TUTOR_POLICY.md",
            "SPOKEN_MATHS_EN.md",
        }
        datas = set(spec_datas_paths(SPEC))
        missing = sorted(name for name in wanted if name not in datas)
        self.assertEqual(missing, [],
                         "runtime data files missing from spec datas: "
                         f"{missing}")
        manifest = json.loads(
            (TREE_ROOT / "installer" / "runtime_manifest.json")
            .read_text(encoding="utf-8"))
        gated = {entry["path"] for entry in manifest["entries"]}
        ungated = sorted(
            name for name in wanted
            if f"_internal/{name}" not in gated)
        self.assertEqual(ungated, [],
                         "runtime data files missing from the "
                         f"runtime manifest gate: {ungated}")

    def test_no_unstaged_data_files_under_core_or_gui(self):
        exempt = {
            "core/domain_routers_LICENCE.md",
            "core/platform/PORTING.md",
            "gui/design_system/DECISIONS.md",
            "gui/design_system/LEDGER.md",
        }
        datas = set(spec_datas_paths(SPEC))
        unstaged = []
        for base in ("core", "gui"):
            for path in sorted((TREE_ROOT / base).rglob("*")):
                if not path.is_file() or path.suffix == ".py":
                    continue
                rel = path.relative_to(TREE_ROOT).as_posix()
                if rel.startswith("gui/assets/") or rel in exempt:
                    continue
                if "__pycache__" in rel:
                    continue
                if rel not in datas:
                    unstaged.append(rel)
        self.assertEqual(unstaged, [],
                         "data files under core/ or gui/ missing "
                         f"from spec datas: {unstaged}")

    def test_game_denylist_path_frozen_aware(self):
        sys.path.insert(0, str(TREE_ROOT))
        try:
            from core import browser_scope
        finally:
            sys.path.remove(str(TREE_ROOT))
        with tempfile.TemporaryDirectory() as tmp:
            old = getattr(sys, "_MEIPASS", None)
            try:
                sys._MEIPASS = tmp
                self.assertEqual(
                    browser_scope._game_denylist_path(),
                    Path(tmp) / "core" / "browser"
                    / "game_denylist.json")
            finally:
                if old is None:
                    delattr(sys, "_MEIPASS")
                else:
                    sys._MEIPASS = old


if __name__ == "__main__":
    unittest.main()
