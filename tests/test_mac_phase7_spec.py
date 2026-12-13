"""Mac Phase 7, Group A — PyInstaller spec + .icns + model staging.

Covers installer/vyuk-mac.spec, installer/make_mac_icon.py,
installer/check_mac_pack.py, and the frozen-layout fixes the
spec's BUNDLE layout required (gui/style.py + gui/sounds.py gui
assets, core/plugin_loader.py plugins, core/browser/
extension_ids.py shipped ids, core/browser/install_register.py
darwin launcher path).

The layout under test is PyInstaller 6.22.3's macOS BUNDLE
layout, verified from its source (building/osx.py +
bootloader/src/pyi_main.c) and an onedir probe build on Linux:
the exe lives at Contents/MacOS/vyuk, sys._MEIPASS is
Contents/Frameworks, DATA entries land in
Contents/Resources/<dest> (dest relative to _internal), and
_internal/ is cross-linked between Resources and Frameworks.
Frozen __file__ is _MEIPASS/<module path> — with NO _internal
segment — so __file__-relative lookups miss the datas on Mac
unless they take the frozen branch. The tests below simulate
that frozen .app layout (plus the Windows onedir layout, to
pin that the fixes change nothing there) with faked seams only:
no Mac exists (D-MAC-6), so the real-Mac run stays UNVERIFIED.

Stdlib unittest only (the repo's shipped-test runner has no
pytest); Pillow-gated tests skip when Pillow is absent, and
the Qt-gated tests skip when PySide6 is absent.
"""

from __future__ import annotations

import ast
import importlib
import io
import os
import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

TREE_ROOT = Path(__file__).resolve().parent.parent
SPEC = TREE_ROOT / "installer" / "vyuk-mac.spec"
WIN_SPEC = TREE_ROOT / "installer" / "vyuk.spec"
ICNS = TREE_ROOT / "installer" / "vyuk-mac.icns"
MAC_SPEC_VERSION_KEYS = (
    "CFBundleShortVersionString", "CFBundleVersion")

try:
    from PIL import Image as _PILImage
except Exception:  # noqa: BLE001 — Pillow optional in the suite
    _PILImage = None

try:
    from PySide6.QtWidgets import QApplication as _QApplication  # noqa: F401
    _QT_AVAILABLE = True
except Exception:  # noqa: BLE001 — Qt optional in the suite
    _QT_AVAILABLE = False

sys.path.insert(0, str(TREE_ROOT))
sys.path.insert(0, str(TREE_ROOT / "tests"))

from test_packaging_drift import derive_dynamic_imports  # noqa: E402

_DERIVED = None


def _derived():
    global _DERIVED
    if _DERIVED is None:
        _DERIVED = derive_dynamic_imports(TREE_ROOT)
    return _DERIVED


# The two Windows-only dynamic loads the Mac spec drops (see
# installer/vyuk-mac.spec, deviation 4), and the pyobjc bridge
# modules it adds (nothing in the tree import_modules them by
# name — the six pyobjc modules statically import them).
# Plus the Tier 0 pair (merge to main, 2026-12-04): "whenever" and
# "aiohappyeyeballs" are dynamic-optional loads with stdlib
# fallbacks, installed by neither workflow — the Windows spec
# dropped them in Tier 0 and the Mac spec mirrors that here.
MAC_HIDDENIMPORT_DROPS = {"pymonctl", "pywinctl",
                          "aiohappyeyeballs", "whenever"}
MAC_HIDDENIMPORT_ADDS = {"objc", "Foundation"}


class _StubResult:
    """What a stubbed PyInstaller call returns (attributes the
    spec reads back: a.pure / a.scripts / a.binaries / a.datas)."""

    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)
        self.pure = ["pure"]
        self.scripts = ["scripts"]
        self.binaries = ["binaries"]
        self.datas = kwargs.get("datas", [])


class _SpecStubs:
    """Stub Analysis/PYZ/EXE/COLLECT/BUNDLE, recording calls."""

    def __init__(self):
        self.calls: dict[str, list] = {}

    def _record(self, name):
        def call(*args, **kwargs):
            self.calls.setdefault(name, []).append((args, kwargs))
            return _StubResult(**kwargs)
        return call

    def namespace(self):
        return {
            "Analysis": self._record("Analysis"),
            "PYZ": self._record("PYZ"),
            "EXE": self._record("EXE"),
            "COLLECT": self._record("COLLECT"),
            "BUNDLE": self._record("BUNDLE"),
        }


def _exec_spec(path, *, specpath=True, environ=None):
    """Exec the spec PyInstaller-style; returns the stubs.

    PyInstaller execs the spec with SPECPATH defined and
    __file__ NOT defined; with specpath=False the __file__
    fallback is exercised instead. `environ` patches
    os.environ for the duration of the exec.
    """
    stubs = _SpecStubs()
    namespace = stubs.namespace()
    namespace["SPECPATH"] = str(path.parent)
    if not specpath:
        del namespace["SPECPATH"]
        namespace["__file__"] = str(path)
    code = compile(path.read_text(encoding="utf-8"), str(path), "exec")
    env = environ if environ is not None else {}
    hooks = types.ModuleType("PyInstaller.utils.hooks")
    hooks.collect_data_files = _fake_collect_data_files
    saved_hooks = sys.modules.get("PyInstaller.utils.hooks")
    sys.modules["PyInstaller.utils.hooks"] = hooks
    try:
        _exec_spec_code(code, namespace, env)
        return stubs
    finally:
        if saved_hooks is None:
            sys.modules.pop("PyInstaller.utils.hooks", None)
        else:
            sys.modules["PyInstaller.utils.hooks"] = saved_hooks


_FAKE_COLLECTED = {
    "llama_cpp": [("/fake/llama_cpp/lib/llama.dll",
                   "llama_cpp/lib")],
    "_sounddevice_data": [
        ("/fake/_sounddevice_data/portaudio-binaries/"
         "libportaudio64bit.dll",
         "_sounddevice_data/portaudio-binaries")],
    "vosk": [(f"/fake/vosk/{name}", "vosk") for name in (
        "libvosk.dll", "libwinpthread-1.dll",
        "libstdc++-6.dll", "libgcc_s_seh-1.dll")],
    "playwright": [
        ("/fake/playwright/driver/node.exe",
         "playwright/driver"),
        ("/fake/playwright/driver/package/cli.js",
         "playwright/driver/package")],
}


def _fake_collect_data_files(package, *args, **kwargs):
    return list(_FAKE_COLLECTED.get(package, []))


def _exec_spec_code(code, namespace, env):
    with mock.patch.dict(os.environ, env, clear=False):
        # The OAuth codes must be absent unless the test says so
        # (the spec writes installer/vyuk_oauth_codes.json when
        # they are present).
        for key in ("GEMINI_OAUTH_CLIENT_ID",
                    "GEMINI_OAUTH_CLIENT_SECRET",
                    "VYUK_REQUIRE_OAUTH_CODES"):
            if key not in env:
                os.environ.pop(key, None)
        exec(code, namespace)  # noqa: S102 — the spec IS the unit


def _analysis_kwargs(stubs):
    assert "Analysis" in stubs.calls, "spec never called Analysis()"
    assert len(stubs.calls["Analysis"]) == 1
    return stubs.calls["Analysis"][0][1]


class MacSpecTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(
            lambda: (TREE_ROOT / "installer"
                     / "vyuk_oauth_codes.json").unlink(missing_ok=True))

    def test_spec_parses(self):
        ast.parse(SPEC.read_text(encoding="utf-8"))

    def test_spec_executes_with_stubs_speccpath(self):
        stubs = _exec_spec(SPEC)
        kwargs = _analysis_kwargs(stubs)
        self.assertEqual(kwargs["pathex"],
                         [str(TREE_ROOT.parent)])
        exe_kwargs = stubs.calls["EXE"][0][1]
        self.assertEqual(exe_kwargs["target_arch"], "universal2")
        self.assertFalse(exe_kwargs["console"])
        self.assertTrue(exe_kwargs["icon"].endswith("vyuk-mac.icns"))
        self.assertFalse(exe_kwargs["upx"])
        bundle_kwargs = stubs.calls["BUNDLE"][0][1]
        self.assertEqual(bundle_kwargs["name"], "VYUK.app")
        self.assertEqual(bundle_kwargs["bundle_identifier"], "com.vyuk")
        plist = bundle_kwargs["info_plist"]
        self.assertEqual(plist["LSMinimumSystemVersion"], "15.0")
        self.assertIn("NSMicrophoneUsageDescription", plist)
        self.assertNotIn("NSCameraUsageDescription", plist)

    def test_spec_executes_with_file_fallback(self):
        # No SPECPATH (older PyInstaller / plain exec): the
        # __file__ fallback must still derive the tree.
        stubs = _exec_spec(SPEC, specpath=False)
        kwargs = _analysis_kwargs(stubs)
        self.assertEqual(kwargs["pathex"], [str(TREE_ROOT.parent)])

    def test_spec_oauth_require_fails_loudly(self):
        with self.assertRaises(SystemExit):
            _exec_spec(SPEC, environ={"VYUK_REQUIRE_OAUTH_CODES": "1"})

    def test_spec_oauth_codes_injected_when_set(self):
        stubs = _exec_spec(SPEC, environ={
            "GEMINI_OAUTH_CLIENT_ID": "test-id.apps.googleusercontent.com",
            "GEMINI_OAUTH_CLIENT_SECRET": "test-secret"})
        kwargs = _analysis_kwargs(stubs)
        generated = TREE_ROOT / "installer" / "vyuk_oauth_codes.json"
        self.assertTrue(generated.is_file())
        oauth_datas = [d for d in kwargs["datas"]
                       if d[0] == str(generated)]
        self.assertEqual(len(oauth_datas), 1)
        self.assertEqual(oauth_datas[0][1], ".")

    def test_spec_datas_sources_exist(self):
        stubs = _exec_spec(SPEC)
        kwargs = _analysis_kwargs(stubs)
        for src, _dest in kwargs["datas"]:
            self.assertTrue(Path(src).exists(),
                            f"datas source missing from the tree: {src}")

    def test_spec_datas_dests_mirror_windows(self):
        # Same dests as installer/vyuk.spec (same _internal-
        # relative layout) — the Mac spec mirrors Windows here.
        mac = _exec_spec(SPEC)
        win = _exec_spec(WIN_SPEC)
        mac_dests = [d for _s, d in _analysis_kwargs(mac)["datas"]]
        win_dests = [d for _s, d in _analysis_kwargs(win)["datas"]]
        self.assertEqual(mac_dests, win_dests)

    def test_spec_datas_sources_are_tree_relative(self):
        stubs = _exec_spec(SPEC)
        kwargs = _analysis_kwargs(stubs)
        for src, _dest in kwargs["datas"]:
            self.assertTrue(
                str(src).startswith(str(TREE_ROOT)),
                f"datas source escapes the tree: {src}")

    def test_hiddenimports_match_derived_rule(self):
        stubs = _exec_spec(SPEC)
        have = set(_analysis_kwargs(stubs)["hiddenimports"])
        expected = ((_derived() - MAC_HIDDENIMPORT_DROPS)
                    | MAC_HIDDENIMPORT_ADDS)
        self.assertEqual(have, expected,
                         f"missing: {sorted(expected - have)}; "
                         f"extra: {sorted(have - expected)}")

    def test_hiddenimports_drop_windows_only(self):
        stubs = _exec_spec(SPEC)
        have = set(_analysis_kwargs(stubs)["hiddenimports"])
        self.assertNotIn("pymonctl", have)
        self.assertNotIn("pywinctl", have)

    def test_hiddenimports_include_pyobjc(self):
        stubs = _exec_spec(SPEC)
        have = set(_analysis_kwargs(stubs)["hiddenimports"])
        for name in ("AVFoundation", "AppKit", "ApplicationServices",
                     "CoreAudio", "CoreFoundation", "Quartz",
                     "objc", "Foundation"):
            self.assertIn(name, have)

    def test_spec_version_tracks_core_version(self):
        from core.version import VERSION
        stubs = _exec_spec(SPEC)
        bundle_kwargs = stubs.calls["BUNDLE"][0][1]
        self.assertEqual(bundle_kwargs["version"], VERSION)
        for key in MAC_SPEC_VERSION_KEYS:
            self.assertEqual(bundle_kwargs["info_plist"][key], VERSION)


@unittest.skipIf(_PILImage is None, "Pillow not installed")
class MacIconTests(unittest.TestCase):
    def _icns_sizes(self):
        with _PILImage.open(ICNS) as im:
            self.assertEqual(im.format, "ICNS")
            return im.info.get("sizes", [])

    def test_icns_exists_and_parses(self):
        self.assertTrue(ICNS.is_file(), "installer/vyuk-mac.icns "
                        "missing — run installer/make_mac_icon.py")
        self.assertTrue(self._icns_sizes())

    def test_icns_has_all_seven_sizes(self):
        covered = sorted({w * s for (w, _h, s) in self._icns_sizes()})
        for size in (16, 32, 64, 128, 256, 512, 1024):
            self.assertIn(size, covered,
                          f"{size}px missing from .icns "
                          f"(covered: {covered})")

    def _icns_element_png(self, ostype):
        raw = ICNS.read_bytes()
        self.assertEqual(raw[:4], b"icns")
        pos = 8
        while pos + 8 <= len(raw):
            found = raw[pos:pos + 4]
            (length,) = struct.unpack(">I", raw[pos + 4:pos + 8])
            self.assertGreaterEqual(length, 8)
            self.assertLessEqual(pos + length, len(raw))
            if found == ostype:
                return raw[pos + 8:pos + length]
            pos += length
        self.fail(f"no {ostype!r} element in .icns")

    def test_icns_1024_transparent_corners(self):
        png = self._icns_element_png(b"ic10")
        with _PILImage.open(io.BytesIO(png)) as im:
            im = im.convert("RGBA")
            self.assertEqual(im.size, (1024, 1024))
            for x, y in ((0, 0), (1023, 0), (0, 1023), (1023, 1023)):
                self.assertEqual(im.getpixel((x, y))[3], 0,
                                 f"corner {(x, y)} is opaque — the "
                                 "icon would show as a square")

    def test_icns_1024_bright_core(self):
        png = self._icns_element_png(b"ic10")
        with _PILImage.open(io.BytesIO(png)) as im:
            im = im.convert("RGBA")
            r, g, b, a = im.getpixel((512, 512))
            self.assertGreater(a, 200)
            self.assertGreater(min(r, g, b), 200)

    def test_icns_is_mini_orb_not_diamond(self):
        # The 128 px image in the .icns must be the mini orb
        # (browser_extension/icons/icon128.png), not the diamond
        # app icon (gui/assets/vyuk_icon.png). Mean absolute
        # pixel difference, measured 2026-12-04: orb 7.53,
        # diamond 72.88 — a 10x margin, so the thresholds below
        # (orb < 25, diamond > 3x orb) have room on both sides.
        png = self._icns_element_png(b"ic07")
        with _PILImage.open(io.BytesIO(png)) as im:
            icns128 = im.convert("RGBA")

        def mad(a, b):
            pa, pb = list(a.getdata()), list(b.getdata())
            return sum(abs(x[0] - y[0]) + abs(x[1] - y[1])
                       + abs(x[2] - y[2]) + abs(x[3] - y[3])
                       for x, y in zip(pa, pb)) / (len(pa) * 4)

        with _PILImage.open(
                TREE_ROOT / "browser_extension" / "icons"
                / "icon128.png") as im:
            orb_diff = mad(icns128, im.convert("RGBA"))
        with _PILImage.open(
                TREE_ROOT / "gui" / "assets"
                / "vyuk_icon.png") as im:
            diamond_diff = mad(
                icns128,
                im.convert("RGBA").resize(
                    (128, 128), _PILImage.LANCZOS))
        self.assertLess(orb_diff, 25,
                        f".icns 128px is not the mini orb "
                        f"(diff {orb_diff:.2f} vs icon128.png)")
        self.assertGreater(diamond_diff, 3 * orb_diff,
                           ".icns 128px is closer to the diamond "
                           "app icon than to the mini orb")

    def test_make_mac_icon_verifies_its_output(self):
        sys.path.insert(0, str(TREE_ROOT / "installer"))
        import make_mac_icon
        self.assertEqual(make_mac_icon._verify_icns(ICNS), [])


def _sparse_file(path: Path, size: int) -> None:
    """A sparse file of `size` bytes (no disk use — st_size is
    what the gate counts)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.truncate(size)


def _fake_macho(path: Path, *, fat: bool = True,
                executable: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes.fromhex("CAFEBABE" if fat else "CFFAEDFE")
                     + b"\x00" * 64)
    path.chmod(0o755 if executable else 0o644)


def _stage_mac_pack(root: Path, *, whisper_mb: int = 11,
                    tesseract: bool = True, tessdata: bool = True,
                    dylibs: bool = True, gguf: bool = False,
                    voices: bool = False) -> None:
    """A staged assets/ dir under `root` (sparse files)."""
    _sparse_file(root / "whisper" / "model.bin",
                 whisper_mb * 1_000_000)
    (root / "whisper" / "config.json").write_text("{}\n")
    if tesseract:
        _fake_macho(root / "ocr" / "tesseract")
    if tessdata:
        (root / "ocr" / "tessdata").mkdir(parents=True, exist_ok=True)
        for lang in ("eng", "hin"):
            (root / "ocr" / "tessdata"
             / f"{lang}.traineddata").write_bytes(b"fake-data")
    if dylibs:
        (root / "ocr" / "lib").mkdir(parents=True, exist_ok=True)
        for name in ("libtesseract.5.dylib", "liblept.5.dylib"):
            (root / "ocr" / "lib" / name).write_bytes(b"")
    if gguf:
        _sparse_file(root / "models" / "Qwen3-1.7B-Q4_K_M.gguf",
                     100_000_000)
    if voices:
        (root / "voices" / "kokoro").mkdir(parents=True, exist_ok=True)
        (root / "voices" / "kokoro" / "kokoro-v1.0.onnx").write_bytes(b"")


class MacPackGateTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(TREE_ROOT))
        sys.path.insert(0, str(TREE_ROOT / "installer"))
        import check_mac_pack
        self.check = check_mac_pack

    def test_pass_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root)
            ok, lines, total = self.check.check_mac_pack(root)
            self.assertTrue(ok, "\n".join(lines))
            self.assertGreater(total, 0)

    def test_missing_assets_dir(self):
        ok, _lines, _total = self.check.check_mac_pack(
            "/definitely/not/a/real/assets/dir")
        self.assertFalse(ok)

    def test_whisper_missing_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root, whisper_mb=0)
            (root / "whisper" / "model.bin").unlink()
            ok, lines, _t = self.check.check_mac_pack(root)
            self.assertFalse(ok)
            self.assertTrue(any("whisper" in line for line in lines))

    def test_gguf_present_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root, gguf=True)
            ok, lines, _t = self.check.check_mac_pack(root)
            self.assertFalse(ok)
            self.assertTrue(any("GGUF" in line for line in lines))

    def test_voices_present_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root, voices=True)
            ok, lines, _t = self.check.check_mac_pack(root)
            self.assertFalse(ok)
            self.assertTrue(any("voice" in line for line in lines))

    def test_tesseract_missing_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root, tesseract=False)
            ok, lines, _t = self.check.check_mac_pack(root)
            self.assertFalse(ok)
            self.assertTrue(any("ocr/tesseract" in line
                                for line in lines))

    def test_tesseract_not_macho_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root)
            (root / "ocr" / "tesseract").write_bytes(b"#!/bin/sh\n")
            ok, _lines, _t = self.check.check_mac_pack(root)
            self.assertFalse(ok)

    def test_tesseract_not_executable_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root)
            (root / "ocr" / "tesseract").chmod(0o644)
            ok, _lines, _t = self.check.check_mac_pack(root)
            self.assertFalse(ok)

    def test_tessdata_missing_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root, tessdata=False)
            ok, _lines, _t = self.check.check_mac_pack(root)
            self.assertFalse(ok)

    def test_lib_missing_dylib_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root)
            (root / "ocr" / "lib" / "liblept.5.dylib").unlink()
            ok, _lines, _t = self.check.check_mac_pack(root)
            self.assertFalse(ok)

    def test_size_cap_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root)
            # A sparse 2.2 GB GGUF-free file: the total alone
            # breaks the cap (st_size is what the gate counts).
            _sparse_file(root / "whisper" / "extra.bin",
                         2_200_000_000)
            ok, lines, _t = self.check.check_mac_pack(root)
            self.assertFalse(ok)
            self.assertTrue(any("2 GiB" in line for line in lines))

    def test_over_target_warns_not_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root, whisper_mb=900)
            ok, lines, _t = self.check.check_mac_pack(root)
            self.assertTrue(ok, "\n".join(lines))
            self.assertTrue(any("WARNING" in line for line in lines))

    def test_verify_sha_mismatch_fails(self):
        # A fake model.bin cannot match the pinned SHA-256.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack(root)
            ok, lines, _t = self.check.check_mac_pack(
                root, verify_sha=True)
            self.assertFalse(ok)
            self.assertTrue(any("SHA-256 mismatch" in line
                                for line in lines))

    def test_main_require_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good"
            _stage_mac_pack(good)
            self.assertEqual(
                self.check.main(["--require", "--assets-dir",
                                 str(good)]), 0)
            bad = Path(tmp) / "bad"
            _stage_mac_pack(bad, gguf=True)
            self.assertEqual(
                self.check.main(["--require", "--assets-dir",
                                 str(bad)]), 1)
            # Without --require a bad pack is a note, not a failure.
            self.assertEqual(
                self.check.main(["--assets-dir", str(bad)]), 0)


class _FrozenLayout:
    """A simulated frozen .app (Mac) or onedir dist (Windows).

    Mac: Contents/MacOS/vyuk + Contents/Frameworks/_internal as
    a symlink to Contents/Resources/_internal (the BUNDLE
    cross-link), with the spec's datas under Resources/_internal.
    Windows: dist/vyuk/vyuk.exe + dist/vyuk/_internal (real).
    """

    def __init__(self, tmp: Path, *, darwin: bool):
        self.darwin = darwin
        if darwin:
            self.app = tmp / "VYUK.app"
            self.exe = self.app / "Contents" / "MacOS" / "vyuk"
            self.meipass = self.app / "Contents" / "Frameworks"
            internal = self.app / "Contents" / "Resources" / "_internal"
            internal.mkdir(parents=True)
            self.meipass.mkdir(parents=True, exist_ok=True)
            (self.meipass / "_internal").symlink_to(
                internal, target_is_directory=True)
            self.internal = internal
            self.assets_root = internal / "assets"
        else:
            self.app = tmp / "vyuk-dist"
            self.exe = self.app / "vyuk" / "vyuk.exe"
            self.meipass = self.app / "vyuk" / "_internal"
            self.internal = self.meipass
            self.internal.mkdir(parents=True)
            # The Windows workflow RELOCATES _internal/assets out
            # to dist/vyuk/assets after the freeze (vyuk.spec
            # header) — the frozen branch resolves <exe_dir>/assets.
            self.assets_root = self.app / "vyuk" / "assets"
        self.exe.parent.mkdir(parents=True, exist_ok=True)
        self.exe.write_bytes(b"fake-exe")
        self.exe.chmod(0o755)
        # The spec's datas, where the freeze puts them.
        (self.internal / "gui" / "assets" / "fonts").mkdir(
            parents=True)
        (self.internal / "gui" / "assets" / "fonts"
         / "Sora.ttf").write_bytes(b"fake-font")
        (self.internal / "plugins").mkdir(parents=True)
        (self.internal / "plugins" / "x.py").write_bytes(b"")
        (self.internal / "browser_extension").mkdir(parents=True)
        (self.internal / "browser_extension"
         / "manifest.json").write_text('{"key": "x"}\n')
        (self.internal / "browser_extension"
         / "extension_ids.json").write_text("{}\n")
        (self.internal / "browser_extension"
         / "host_launcher").write_bytes(b"fake-launcher")
        (self.internal / "browser_extension"
         / "host_launcher").chmod(0o755)
        (self.internal / "vyuk_oauth_codes.json").write_text("{}\n")
        # The staged assets (Whisper + Tesseract + tessdata).
        assets = self.assets_root
        _sparse_file(assets / "whisper" / "model.bin", 11_000_000)
        _fake_macho(assets / "ocr" / "tesseract")
        (assets / "ocr" / "tessdata").mkdir(parents=True)
        for lang in ("eng", "hin"):
            (assets / "ocr" / "tessdata"
             / f"{lang}.traineddata").write_bytes(b"fake-data")

    def patch_sys(self):
        """Patch sys.* to the simulated frozen process; returns
        the cleanup (use as a context manager via ExitStack, or
        call .__enter__/. __exit__ through mock.patch)."""
        patches = [
            mock.patch.object(sys, "frozen", True, create=True),
            mock.patch.object(sys, "_MEIPASS", str(self.meipass),
                              create=True),
            mock.patch.object(sys, "platform",
                              "darwin" if self.darwin else "win32"),
            mock.patch.object(sys, "executable", str(self.exe)),
            mock.patch.dict(os.environ, {}, clear=False),
        ]
        for p in patches:
            p.start()
        os.environ.pop("NOVA_ASSETS_DIR", None)
        return patches

    @staticmethod
    def unpatch(patches):
        for p in reversed(patches):
            p.stop()


class FrozenLayoutTests(unittest.TestCase):
    def test_mac_frozen_layout_resolves(self):
        from core.voice.local_assets_model import bundled_assets_dir
        from core.voice.local_assets_tesseract import (
            tessdata_dir, tesseract_path)
        from gui.sounds import _gui_assets_dir as sounds_assets
        from gui.style import _gui_assets_dir as style_assets
        from core.plugin_loader import _frozen_contents_dir
        from core.browser.extension_ids import (
            _config_path, _manifest_path)
        from core.browser.install_register import darwin_launcher_path
        with tempfile.TemporaryDirectory() as tmp:
            layout = _FrozenLayout(Path(tmp), darwin=True)
            patches = layout.patch_sys()
            try:
                internal = layout.internal
                # _MEIPASS-derived paths (Frameworks/_internal/...)
                # resolve through the BUNDLE cross-link to the
                # staged Resources/_internal/... files.
                meipass_internal = layout.meipass / "_internal"
                # Assets root: the Resources/_internal candidate
                # (built from sys.executable, not _MEIPASS).
                self.assertEqual(bundled_assets_dir(), internal / "assets")
                # Tesseract: the staged binary, exec bit intact.
                self.assertEqual(tesseract_path(),
                                 internal / "assets" / "ocr" / "tesseract")
                self.assertEqual(tessdata_dir(),
                                 internal / "assets" / "ocr" / "tessdata")
                # Gui assets (fonts/earcons) via the frozen branch
                # (style's helper returns str; sounds' returns Path).
                self.assertEqual(Path(style_assets()),
                                 meipass_internal / "gui" / "assets")
                self.assertTrue(Path(style_assets()).is_dir())
                self.assertEqual(sounds_assets(),
                                 meipass_internal / "gui" / "assets")
                self.assertTrue(sounds_assets().is_dir())
                # Plugins via the frozen branch.
                self.assertEqual(_frozen_contents_dir(), meipass_internal)
                # Extension ids via the frozen branch (the old
                # __file__ path missed by one level).
                self.assertEqual(_manifest_path(),
                                 meipass_internal / "browser_extension"
                                 / "manifest.json")
                self.assertTrue(_manifest_path().is_file())
                self.assertEqual(_config_path(),
                                 meipass_internal / "browser_extension"
                                 / "extension_ids.json")
                self.assertTrue(_config_path().is_file())
                # Launcher: the _internal candidate first.
                launcher = darwin_launcher_path(layout.app, frozen=True)
                self.assertEqual(
                    launcher,
                    meipass_internal / "browser_extension"
                    / "host_launcher")
                self.assertTrue(launcher.is_file())
            finally:
                _FrozenLayout.unpatch(patches)

    def test_mac_frozen_plugins_dir_reloads(self):
        # PLUGINS_DIR is a module-level constant: reload the
        # module under the frozen patch and read it back.
        import core.plugin_loader as loader
        with tempfile.TemporaryDirectory() as tmp:
            layout = _FrozenLayout(Path(tmp), darwin=True)
            patches = layout.patch_sys()
            try:
                importlib.reload(loader)
                self.assertEqual(loader.PLUGINS_DIR,
                                 layout.meipass / "_internal" / "plugins")
                self.assertTrue(loader.PLUGINS_DIR.is_dir())
            finally:
                _FrozenLayout.unpatch(patches)
                importlib.reload(loader)
            self.assertEqual(
                loader.PLUGINS_DIR,
                Path(loader.__file__).resolve().parent.parent
                / "plugins")

    def test_windows_frozen_layout_unchanged(self):
        # The same fixes must resolve to the paths Windows frozen
        # builds always used (__file__-relative) — byte-identical
        # behaviour there, except extension_ids, which was broken
        # (it looked under _internal/voice_assistant/) and is now
        # fixed to _internal/browser_extension.
        from gui.sounds import _gui_assets_dir as sounds_assets
        from core.plugin_loader import _frozen_contents_dir
        from core.browser.extension_ids import (
            _config_path, _manifest_path)
        from core.voice.local_assets_model import bundled_assets_dir
        with tempfile.TemporaryDirectory() as tmp:
            layout = _FrozenLayout(Path(tmp), darwin=False)
            patches = layout.patch_sys()
            try:
                internal = layout.internal
                self.assertEqual(sounds_assets(),
                                 internal / "gui" / "assets")
                self.assertEqual(_frozen_contents_dir(), internal)
                self.assertEqual(_manifest_path(),
                                 internal / "browser_extension"
                                 / "manifest.json")
                self.assertEqual(_config_path(),
                                 internal / "browser_extension"
                                 / "extension_ids.json")
                # <exe_dir>/assets: the Windows frozen branch
                # (the workflow relocates _internal/assets there).
                self.assertEqual(bundled_assets_dir(),
                                 layout.assets_root)
            finally:
                _FrozenLayout.unpatch(patches)

    def test_source_run_paths_unchanged(self):
        # Not frozen: every lookup is the __file__-relative path
        # the tree has always used, pointing at real tree files.
        from core.browser.extension_ids import (
            _config_path, _manifest_path)
        from gui.sounds import _gui_assets_dir as sounds_assets
        self.assertFalse(getattr(sys, "frozen", False))
        self.assertEqual(
            _manifest_path(),
            TREE_ROOT / "browser_extension" / "manifest.json")
        self.assertTrue(_manifest_path().is_file())
        self.assertEqual(
            _config_path(),
            TREE_ROOT / "browser_extension" / "extension_ids.json")
        self.assertTrue(_config_path().is_file())
        self.assertEqual(sounds_assets(), TREE_ROOT / "gui" / "assets")
        self.assertTrue((sounds_assets() / "fonts").is_dir())


@unittest.skipIf(not _QT_AVAILABLE, "PySide6 not installed")
class FrozenStyleTests(unittest.TestCase):
    def test_mac_frozen_style_assets(self):
        from gui.style import _gui_assets_dir as style_assets
        with tempfile.TemporaryDirectory() as tmp:
            layout = _FrozenLayout(Path(tmp), darwin=True)
            patches = layout.patch_sys()
            try:
                self.assertEqual(Path(style_assets()),
                                 layout.meipass / "_internal"
                                 / "gui" / "assets")
                self.assertTrue(Path(style_assets()).is_dir())
            finally:
                _FrozenLayout.unpatch(patches)


if __name__ == "__main__":
    unittest.main()
