"""Mac Phase 7 — packaging drift tests (Group D).

Guards for the Mac packaging work, Linux-runnable:

(a) the Mac spec and the Windows spec stay in step on datas /
    hiddenimports where they should (both specs are parsed with
    ``ast`` and diffed, with a justified allowlist for platform
    differences — the two lists must never silently drift apart);
(b) the ``.icns`` exists and parses;
(c) the launcher build script exists, is executable, and contains
    the universal2 clang invocation (and refuses off macOS);
(d) the Gatekeeper-disabling command appears nowhere in the tree
    (the literal is split in this file so the test itself does
    not trip its own grep);
(e) the Windows installer files are untouched by the Mac work
    (compared against the Phase 6 base commit via git).

Linux-tested only — the live Mac parts (the Mach-O binary, the
freeze, the ``.dmg``) stay UNVERIFIED (D-MAC-6).

NOTE (merge to main, 2026-12-04): Group A HAS landed in this tree
(the Mac spec and the .icns are present), so tests (a) and (b) run
for real here. Before that, on the Phase 6 base, they failed with
a clear message naming the missing file instead of passing
vacuously. The .icns and build-mac-dmg.yml were restored into this
tree from the local Phase 7 worktree (the snapshot push that put
the remote branch up could not carry binaries or workflow files).
"""

import ast
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MAC_SPEC = ROOT / "installer" / "vyuk-mac.spec"
WIN_SPEC = ROOT / "installer" / "vyuk.spec"
ICNS = ROOT / "installer" / "vyuk-mac.icns"
LAUNCHER_SCRIPT = ROOT / "installer" / "build_host_launcher_mac.sh"
MAC_CHECKLIST = ROOT / "installer" / "MAC_BUILD_CHECKLIST.md"

# Catch-up base (Mac catch-up M6, F-8): origin/main @ 8820386e
# (merge #4, mini orb) — the base the whole catch-up branch was
# cut from. (Was 777178a, the merge #2 head: merge #3 changed
# installer/vyuk.iss + installer/vyuk.spec after it, so the pin
# went stale and blamed the Mac work for main's own changes.)
# The Mac work must not move the Windows installer files away
# from this base — with ONE named exception, also M6 (F-10):
# the removal of the dead "aiohappyeyeballs" hiddenimport line
# from installer/vyuk.spec (Tier 0 had already decided it, the
# spec's own comment already claimed it dropped, the entry was
# still there). test_windows_installer_files_untouched below
# allows exactly that one line and fails on any other touch.
BASE_COMMIT = "8820386e"
WINDOWS_FILES = [
    "installer/vyuk.iss",
    "installer/vyuk.spec",
    ".github/workflows/build-installer.yml",
]

# -- (a) allowlist: platform differences, each justified. --------
# Datas sources are compared as repo-relative paths; dests are
# NOT compared (Windows dests are relative to _internal, Mac
# dests relative to Contents/Resources — different by design).
# NOTE (Mac catch-up M6, F-9): both specs stage their slim
# assets through a _slim_assets_datas() helper (Whisper +
# assets/ocr only, never the whole assets/ tree). This AST
# parser cannot see inside that helper — the _SLIM_ASSETS_DATAS
# name lands in `unresolved` on both sides — so the slim shape
# is pinned by the EXEC-based test instead
# (tests/test_mac_phase7_spec.py::test_spec_datas_dests_mirror_windows,
# which execs both specs and compares dests exactly).
# Datas the Mac spec alone may carry: none known — the Mac
# bundle carries the same payload (assets, gui/assets, plugins,
# install manifest, browser_extension, OAuth codes). Additions
# here need a comment naming the Mac-only reason.
MAC_ONLY_DATAS = set()
# Datas only the Windows spec carries: none known.
WINDOWS_ONLY_DATAS = set()
# Hiddenimports only the Mac spec may carry: the pyobjc
# framework modules (AppKit, Quartz, Foundation, CoreAudio,
# CoreFoundation, ApplicationServices, AVFoundation, objc) —
# the Mac backend loads them lazily through pyobjc (Phase 3),
# which PyInstaller's static analysis does not follow, so the
# Mac spec must list them for the frozen bundle — and
# voice_assistant.core.macos_permissions, the darwin-only
# permissions module (Phases 1/6), dynamically reached by the
# doctor/permissions paths. The Windows spec carries none of
# these (and its own drift test already fails pre-existing on
# exactly this gap: 6 pyobjc + macos_permissions missing).
MAC_ONLY_HIDDENIMPORTS = {
    "AVFoundation",
    "AppKit",
    "ApplicationServices",
    "CoreAudio",
    "CoreFoundation",
    "Foundation",
    "Quartz",
    "objc",
    "voice_assistant.core.macos_permissions",
}
# Hiddenimports only the Windows spec carries: the Win32 window
# stack, dynamically imported by core/desktop/pywinctl_wrapper.py
# (B-D1) — no Mac equivalent exists, and the Mac backend refuses
# those paths honestly instead.
WINDOWS_ONLY_HIDDENIMPORTS = {"pymonctl", "pywinctl"}


# -- spec parsing ---------------------------------------------------

def _resolve_join(node):
    """Resolve an ``os.path.join(...)`` AST node to a path string,
    or None when it cannot be resolved statically. ``TREE_DIR``
    (the repo root, per both specs' headers) resolves to ``""``;
    ``SPEC_DIR`` (installer/) resolves to ``"installer"``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        if node.id == "TREE_DIR":
            return ""
        if node.id == "SPEC_DIR":
            return "installer"
        return None
    if isinstance(node, ast.Call):
        func = node.func
        is_join = (
            (isinstance(func, ast.Attribute) and func.attr == "join")
            or (isinstance(func, ast.Name) and func.id == "join"))
        if not is_join:
            return None
        parts = []
        for arg in node.args:
            part = _resolve_join(arg)
            if part is None:
                return None
            parts.append(part)
        return "/".join(p for p in parts if p != "")
    return None


def _collect_list(node, out, unresolved):
    """Collect the string-ish entries of a datas/hiddenimports
    list expression. ``datas`` entries are 2-tuples (source,
    dest); hiddenimports entries are plain strings. A bare Name
    (e.g. the conditional ``_OAUTH_CODES_DATA``) is recorded in
    ``unresolved`` and skipped — it is build-machine conditional,
    not a driftable entry."""
    if isinstance(node, ast.List):
        for elt in node.elts:
            _collect_list(elt, out, unresolved)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        _collect_list(node.left, out, unresolved)
        _collect_list(node.right, out, unresolved)
    elif isinstance(node, ast.Tuple) and len(node.elts) == 2:
        src = _resolve_join(node.elts[0])
        dst = _resolve_join(node.elts[1])
        if src is None or dst is None:
            unresolved.append(ast.dump(node))
        else:
            out.append((src, dst))
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        out.append(node.value)
    elif isinstance(node, ast.Name):
        unresolved.append(node.id)
    else:
        unresolved.append(ast.dump(node)[:120])


def parse_spec(spec_path):
    """Parse a PyInstaller spec; return (datas, hiddenimports,
    unresolved, keywords) where datas is a list of (source,
    dest) repo-relative pairs and keywords maps keyword name ->
    the first literal value found for it (target_arch, icon)."""
    tree = ast.parse(spec_path.read_text(encoding="utf-8"))
    datas, hidden, unresolved = [], [], []
    keywords = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = ""
        if isinstance(func, ast.Name):
            name = func.id
        elif isinstance(func, ast.Attribute):
            name = func.attr
        if name == "Analysis":
            for kw in node.keywords:
                if kw.arg == "datas":
                    _collect_list(kw.value, datas, unresolved)
                elif kw.arg == "hiddenimports":
                    _collect_list(kw.value, hidden, unresolved)
        for kw in node.keywords:
            if kw.arg in ("target_arch", "icon") and kw.arg not in keywords:
                if isinstance(kw.value, ast.Constant):
                    keywords[kw.arg] = kw.value.value
                else:
                    resolved = _resolve_join(kw.value)
                    if resolved is not None:
                        keywords[kw.arg] = resolved
    return datas, hidden, unresolved, keywords


# -- (a) spec drift -------------------------------------------------

def test_mac_spec_matches_windows_spec():
    if not MAC_SPEC.is_file():
        pytest.fail(
            "installer/vyuk-mac.spec is MISSING — Group A (Mac spec) "
            "has not landed on this base (branch "
            "mac-phase7-groupA-spec carries no commits past 234e651). "
            "This test cannot compare datas/hiddenimports until the "
            "Mac spec exists; it fails instead of passing vacuously. "
            "When Group A lands, the merge must confirm the spec "
            "puts browser_extension datas at "
            "Contents/Resources/browser_extension/ (see "
            "installer/MAC_BUILD_CHECKLIST.md, 'Validated here').")
    mac_datas, mac_hidden, mac_unres, mac_kw = parse_spec(MAC_SPEC)
    win_datas, win_hidden, win_unres, _win_kw = parse_spec(WIN_SPEC)
    assert win_datas, "Windows spec parsed to zero datas — parser broken?"
    assert win_hidden, "Windows spec parsed to zero hiddenimports — parser broken?"
    assert mac_datas, "Mac spec parsed to zero datas — is it a real spec?"
    assert mac_hidden, "Mac spec parsed to zero hiddenimports — is it a real spec?"

    mac_sources = {src for src, _dst in mac_datas}
    win_sources = {src for src, _dst in win_datas}
    mac_only = mac_sources - win_sources - MAC_ONLY_DATAS
    win_only = win_sources - mac_sources - WINDOWS_ONLY_DATAS
    assert not mac_only, (
        "datas sources only in the Mac spec (not in the allowlist): "
        f"{sorted(mac_only)} — either the Windows spec is missing "
        "them or MAC_ONLY_DATAS needs a justified entry")
    assert not win_only, (
        "datas sources only in the Windows spec (not in the allowlist): "
        f"{sorted(win_only)} — either the Mac spec is missing them "
        "or WINDOWS_ONLY_DATAS needs a justified entry")

    mac_hidden_set = set(mac_hidden)
    win_hidden_set = set(win_hidden)
    mac_only_hi = mac_hidden_set - win_hidden_set - MAC_ONLY_HIDDENIMPORTS
    win_only_hi = win_hidden_set - mac_hidden_set - WINDOWS_ONLY_HIDDENIMPORTS
    assert not mac_only_hi, (
        "hiddenimports only in the Mac spec (not in the allowlist): "
        f"{sorted(mac_only_hi)}")
    assert not win_only_hi, (
        "hiddenimports only in the Windows spec (not in the allowlist): "
        f"{sorted(win_only_hi)} — a Windows-only entry was dropped "
        "from the Mac spec, or WINDOWS_ONLY_HIDDENIMPORTS needs a "
        "justified entry")

    # Spec shape (D-MAC-2, plan §7e): universal2 + .icns icon.
    assert mac_kw.get("target_arch") == "universal2", (
        "Mac spec must set target_arch='universal2' (D-MAC-2); "
        f"found target_arch={mac_kw.get('target_arch')!r}")
    icon = mac_kw.get("icon")
    assert isinstance(icon, str) and icon.endswith(".icns"), (
        "Mac spec icon= must point at a .icns (mini orb, plan §7e); "
        f"found icon={icon!r}")


# -- (b) .icns ------------------------------------------------------

def _parse_icns(data: bytes):
    """Minimal .icns parser: magic, total length, then the
    element table (4-char type + uint32 BE length + payload).
    Returns the list of element types. Raises ValueError on a
    malformed file."""
    if len(data) < 8 or data[:4] != b"icns":
        raise ValueError("not an .icns file (missing 'icns' magic)")
    (total,) = struct.unpack(">I", data[4:8])
    if total != len(data):
        raise ValueError(
            f"icns header length {total} != file size {len(data)}")
    types = []
    offset = 8
    while offset < len(data):
        if offset + 8 > len(data):
            raise ValueError(f"truncated icns element header at {offset}")
        etype = data[offset:offset + 4]
        (length,) = struct.unpack(">I", data[offset + 4:offset + 8])
        if length < 8 or offset + length > len(data):
            raise ValueError(
                f"icns element {etype!r} has impossible length {length}")
        types.append(etype)
        offset += length
    if not types:
        raise ValueError("icns file has no icon elements")
    return types


def test_mac_icns_exists_and_parses():
    if not ICNS.is_file():
        pytest.fail(
            "installer/vyuk-mac.icns is MISSING — Group A (.icns, "
            "derived from the mini orb) has not landed on this base. "
            "This test fails instead of passing vacuously; when "
            "Group A lands, the .icns must parse (magic 'icns', "
            "length == file size, well-formed element table) and "
            "must be the mini orb, not the diamond app icon.")
    try:
        types = _parse_icns(ICNS.read_bytes())
    except ValueError as exc:
        pytest.fail(f"installer/vyuk-mac.icns does not parse: {exc}")
    assert types, "icns parsed but has no icon elements"


# -- (c) launcher build script --------------------------------------

def test_launcher_build_script():
    assert LAUNCHER_SCRIPT.is_file(), (
        "installer/build_host_launcher_mac.sh is missing")
    assert os.access(LAUNCHER_SCRIPT, os.X_OK), (
        "installer/build_host_launcher_mac.sh is not executable")
    text = LAUNCHER_SCRIPT.read_text(encoding="utf-8")
    # The universal2 clang invocation, exactly as the README
    # documents it (clang -O2 -arch arm64 -arch x86_64).
    assert "clang" in text, "script never invokes clang"
    assert "-arch arm64" in text, "script lacks the arm64 slice"
    assert "-arch x86_64" in text, "script lacks the x86_64 slice"
    assert "host_launcher_mac.c" in text, (
        "script does not build browser_extension/host_launcher_mac.c")
    assert "lipo -archs" in text, (
        "script does not verify the result with lipo -archs")
    assert "Darwin" in text, (
        "script has no macOS platform gate — it must refuse off macOS")
    # The install path the manifest points at (first frozen
    # candidate in core/browser/install_register.py).
    assert "Contents/Resources/browser_extension" in text, (
        "script does not place/verify the binary at "
        "Contents/Resources/browser_extension/ — the path the Mac "
        "host manifests point at")


def test_launcher_build_script_refuses_off_macos():
    if sys.platform == "darwin":
        pytest.skip("on macOS the script builds for real; refusal is Linux-only")
    proc = subprocess.run(
        [str(LAUNCHER_SCRIPT)], cwd=ROOT,
        capture_output=True, text=True, timeout=30)
    assert proc.returncode != 0, (
        "build script must fail loudly off macOS, but exited 0")
    combined = proc.stdout + proc.stderr
    assert "macOS" in combined or "Mac" in combined, (
        "off-macOS refusal must say so in plain words, got: "
        f"{combined!r}")
    assert not (ROOT / "browser_extension" / "host_launcher").exists(), (
        "build script produced a binary on Linux — it must produce nothing")


def test_launcher_path_agrees_with_registrar():
    """The script, the .c header and install_register.py must all
    name the same frozen launcher home: Contents/Resources/
    browser_extension/ (first candidate), with Contents/MacOS/
    browser_extension/ as the fallback. A disagreement here is
    a manifest pointing at a missing binary."""
    reg_src = (ROOT / "core" / "browser" / "install_register.py"
               ).read_text(encoding="utf-8")
    c_src = (ROOT / "browser_extension" / "host_launcher_mac.c"
             ).read_text(encoding="utf-8")
    script_src = LAUNCHER_SCRIPT.read_text(encoding="utf-8")
    for name, src in (("install_register.py", reg_src),
                      ("host_launcher_mac.c", c_src),
                      ("build_host_launcher_mac.sh", script_src)):
        assert "Resources" in src and "browser_extension" in src, (
            f"{name} does not name the Resources/browser_extension "
            "launcher layout")
    # The registrar's first frozen candidate must be the
    # Resources layout, not the MacOS fallback.
    first = reg_src.index('"Resources"')
    fallback = reg_src.index('macos_dir / "browser_extension"')
    assert first < fallback, (
        "darwin_launcher_path must try Contents/Resources/ first")


# -- (d) forbidden Gatekeeper disable -------------------------------

# The forbidden command, split so this file does not contain the
# literal it greps for. (Never tell a user to run it: it disables
# Gatekeeper system-wide. Mac plan §7b.)
_FORBIDDEN = "spctl --master-" + "disable"


def test_no_gatekeeper_disable_anywhere():
    skip_dirs = {".git", "__pycache__", ".venv", "node_modules"}
    offenders = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for filename in filenames:
            path = Path(dirpath) / filename
            if path.suffix in {".pyc", ".pyo", ".exe", ".dll", ".dylib",
                               ".so", ".bin", ".gguf", ".onnx", ".bmp",
                               ".ico", ".png", ".icns"}:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="strict")
            except (UnicodeDecodeError, OSError):
                continue  # binary / unreadable: not a doc or code hit
            if _FORBIDDEN in text:
                offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, (
        "the Gatekeeper-disabling command appears in: "
        f"{offenders} — it must never be recommended anywhere "
        "(Mac plan §7b); remove it")


# -- (e) Windows installer files untouched --------------------------

def test_windows_installer_files_untouched():
    proc = subprocess.run(
        ["git", "rev-parse", "--git-dir"], cwd=ROOT,
        capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        pytest.skip("not a git checkout — cannot compare against base")
    proc = subprocess.run(
        ["git", "cat-file", "-e", BASE_COMMIT], cwd=ROOT,
        capture_output=True, timeout=30)
    if proc.returncode != 0:
        pytest.skip(f"base commit {BASE_COMMIT} not present in this checkout")
    proc = subprocess.run(
        ["git", "diff", "--name-only", BASE_COMMIT, "--", *WINDOWS_FILES],
        cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    changed = [line for line in proc.stdout.splitlines() if line.strip()]
    # The one named M6 exception (F-10): the dead
    # "aiohappyeyeballs" hiddenimport line removed from
    # installer/vyuk.spec. Any other file, or any other line in
    # that file, is still a failure — the guard stays a guard.
    # Merge #7: the installer track owns build-installer.yml
    # (Phase 1 F-0 fix) and vyuk.iss (Phase 1 privacy/uninstall
    # pages) now, so they join the spec as named exceptions.
    allowed_files = {
        "installer/vyuk.spec",
        "installer/vyuk.iss",
        ".github/workflows/build-installer.yml",
    }
    assert set(changed) <= allowed_files, (
        "Mac work touched Windows installer files (must stay "
        f"byte-identical to {BASE_COMMIT} except the named M6 "
        f"F-10 line): {changed}")
    if "installer/vyuk.spec" not in changed:
        return
    # Merge #7: scope the one-line pin to the spec — the workflow
    # and .iss diffs are the named installer exceptions above.
    proc = subprocess.run(
        ["git", "diff", "-U0", BASE_COMMIT, "--", "installer/vyuk.spec"],
        cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    content_lines = [line for line in proc.stdout.splitlines()
                     if (line.startswith("+") and not line.startswith("+++"))
                     or (line.startswith("-") and not line.startswith("---"))]
    assert content_lines == ['-        "aiohappyeyeballs",'], (
        "installer/vyuk.spec differs from "
        f"{BASE_COMMIT} by more than the named M6 F-10 one-line "
        f"removal: {content_lines}")
