"""Mac Phase 7, Group B — .dmg build workflow + $0 Gatekeeper flow.

Tests for the Mac release build: the new .github/workflows/
build-mac-dmg.yml (separate from the Windows job), the
installer/build_mac_dmg.sh .dmg builder, the
installer/MAC_RELEASE_NOTES.md release page, and the darwin-only
first-run guide page in the onboarding wizard.

Linux-tested only. The runner build itself is UNVERIFIED
(D-MAC-6: no real Mac is available) — the workflow's verify steps
are written to fail loudly on the runner instead of shipping a
broken .app, and the group record
(~/workspace/VYUK-mac-phase7-groupB.md) states what is still
unproven on a real Mac.

Two Group A deliverables are referenced but do not exist on this
branch yet (Group A owns them; the merge reconciles the names if
they land differently): installer/vyuk-mac.spec and
installer/check_mac_pack.py. They are declared in
GROUP_A_ASSUMED_PATHS below — the reference test fails if any
OTHER referenced path is missing, and fails if the assumed set
drifts from exactly those two.
"""

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MAC_WORKFLOW = ROOT / ".github" / "workflows" / "build-mac-dmg.yml"
WIN_WORKFLOW = ROOT / ".github" / "workflows" / "build-installer.yml"
DMG_SCRIPT = ROOT / "installer" / "build_mac_dmg.sh"
RELEASE_NOTES = ROOT / "installer" / "MAC_RELEASE_NOTES.md"

# The Windows workflow's sha256 at the base commit (234e651,
# mac-phase6-audio-hotkeys-permissions). This file must not change
# as a side effect of the Mac work — if the Windows job ever needs
# a deliberate change, update this pin in the same commit and say
# why in the commit message.
# Merge #7: updated to the installer Phase 1 workflow (the F-0
# fix — Lite staging deleted, Stage Whisper added, Verify now
# Whisper-present + GGUF-absent). The digest below is exactly
# install-phase5's workflow; the guard still fails on any other
# change to the file.
# Merge of main @ e8cbad2 into mac-install-phase1 (2026-12-07):
# main's workflow moved again since the install-phase5 pin
# (Phase 1 Slim pipeline wording + draft-Release step +
# contents: write for the release step). The Mac work did not
# touch the file — the merged tree's copy is byte-identical to
# main's (verified: sha256 of origin/main's copy matches).
WIN_WORKFLOW_SHA256 = (
    "88a064b5901b5c0c6eefb41ba427e9462879aed4ba5ebae1850c9d7d55d86ed6"
)

# Group A-owned paths the Mac workflow references before they
# exist on this branch. The reference test treats exactly these
# as declared assumptions; anything else missing is a failure.
GROUP_A_ASSUMED_PATHS = frozenset({
    "installer/vyuk-mac.spec",
    "installer/check_mac_pack.py",
})

# The one string that must never appear in the tree's docs or
# code (plan §7b: disabling Gatekeeper system-wide is a security
# downgrade no commercial product may recommend). It appears
# here exactly once — in this constant — held split across two
# literals so a whole-tree grep for it (e.g. the Phase 7 drift
# test) does not trip on this test file itself; the constant's
# value is the full string.
FORBIDDEN_GATEKEEPER_DISABLE = "spctl --master-" + "disable"


def _mac_workflow_text() -> str:
    return MAC_WORKFLOW.read_text(encoding="utf-8")


# ------------------------------------------------------------------ workflow

def test_mac_workflow_exists_and_is_separate_from_windows():
    assert MAC_WORKFLOW.is_file()
    assert WIN_WORKFLOW.is_file()
    assert MAC_WORKFLOW.resolve() != WIN_WORKFLOW.resolve()
    text = _mac_workflow_text()
    assert "Build Mac .dmg" in text


def test_mac_workflow_is_dispatch_only_and_macos():
    text = _mac_workflow_text()
    assert "workflow_dispatch" in text
    assert "runs-on: macos-15" in text
    assert "windows-latest" not in text
    assert "push:" not in text and "pull_request:" not in text


def test_mac_workflow_has_no_windows_job_steps():
    text = _mac_workflow_text()
    lowered = text.lower()
    for banned in ("windows-latest", "innosetup", "iscc", ".iss",
                   "choco ", ".exe", "powershell"):
        assert banned not in lowered, f"Windows-only step leaked in: {banned}"


def test_mac_workflow_yaml_parses_and_names_macos_runner():
    yaml = pytest.importorskip("yaml")
    data = yaml.safe_load(MAC_WORKFLOW.read_text(encoding="utf-8"))
    assert data["name"] == "Build Mac .dmg"
    assert "workflow_dispatch" in (data.get(True) or data.get("on") or {})
    job = data["jobs"]["build"]
    assert str(job["runs-on"]).startswith("macos-")


def test_mac_workflow_checks_out_as_voice_assistant():
    # main.py imports voice_assistant.core — the spec derives
    # pathex from the folder name, exactly as on Windows.
    text = _mac_workflow_text()
    assert "path: voice_assistant" in text
    assert "working-directory: voice_assistant" in text


def test_mac_workflow_oauth_codes_gate_and_freeze():
    text = _mac_workflow_text()
    assert "GEMINI_OAUTH_CLIENT_ID" in text
    assert "GEMINI_OAUTH_CLIENT_SECRET" in text
    assert 'VYUK_REQUIRE_OAUTH_CODES: "1"' in text
    assert "python installer/check_oauth_codes.py --require" in text
    assert ("pyinstaller --noconfirm --clean installer/vyuk-mac.spec"
            in text)


def test_mac_workflow_calls_group_a_pack_gate():
    # The workflow CALLS the Group A gate; it does not
    # re-implement it. Name + flags mirror check_lite_pack.py.
    text = _mac_workflow_text()
    assert ("python installer/check_mac_pack.py --require --verify-sha"
            in text)


def test_mac_workflow_builds_host_launcher_before_freeze():
    # Merge fix (Group D): the launcher must be compiled BEFORE
    # the freeze, or the spec's browser_extension datas carry no
    # binary and the registered manifest points at a missing
    # launcher. The script itself verifies both lipo slices.
    text = _mac_workflow_text()
    assert "bash installer/build_host_launcher_mac.sh" in text
    assert (text.index("bash installer/build_host_launcher_mac.sh")
            < text.index("pyinstaller --noconfirm --clean "
                         "installer/vyuk-mac.spec"))


def test_mac_workflow_copies_manifest_to_bundle_root():
    # Merge fix (Group C): the Mac updater requires the signed
    # install manifest (+ .sig) at the bundle root, but the spec
    # ships it as datas under Contents/Resources/_internal/ — so
    # the workflow copies it to dist/VYUK.app/ after the freeze,
    # mirroring the Windows relayout copy to the dist root, and
    # fails loudly if the bundle has no manifest at all.
    text = _mac_workflow_text()
    assert 'APP="dist/VYUK.app"' in text
    assert '"$APP/install_manifest.json"' in text
    assert '"$APP/install_manifest.json.sig"' in text
    assert (text.index("pyinstaller --noconfirm --clean "
                       "installer/vyuk-mac.spec")
            < text.index('"$APP/install_manifest.json"'))


def test_mac_workflow_stages_whisper_resumably():
    # Whisper snapshot staged with resumable curl, from the repo
    # the app's own first-run downloader uses.
    text = _mac_workflow_text()
    assert "Systran/faster-whisper-small" in text
    assert "assets/whisper/model.bin" in text
    assert "curl " in text and "-C -" in text


def test_mac_workflow_signs_ad_hoc_and_builds_dmg_with_hdiutil():
    text = _mac_workflow_text()
    assert "codesign --force --deep --sign - dist/VYUK.app" in text
    assert "codesign --verify" in text
    assert "bash installer/build_mac_dmg.sh dist/VYUK.app" in text
    # The ad-hoc sign must never be presented as a Gatekeeper
    # bypass in the workflow itself.
    assert "NOT a Gatekeeper bypass" in text


def test_mac_workflow_verifies_bundle_and_universal2():
    text = _mac_workflow_text()
    assert "dist/VYUK.app/Contents/MacOS/vyuk" in text
    assert "vyuk_oauth_codes.json" in text
    assert "whisper/model.bin" in text
    assert "lipo -info dist/VYUK.app/Contents/MacOS/vyuk" in text
    assert "universal2" in text


def test_mac_workflow_uploads_dmg_and_frozen_app():
    text = _mac_workflow_text()
    assert "name: vyuk-mac-dmg-6.3.0" in text
    assert "name: vyuk-mac-frozen-6.3.0" in text
    assert "installer/VYUK-6.3.0-mac.dmg" in text
    assert "dist/VYUK.app" in text


def test_mac_workflow_references_only_existing_or_declared_paths():
    """Every installer/* path and requirements.txt the workflow
    names must exist in the tree — except exactly the Group A
    assumed paths, which are declared, not silently missing."""
    text = _mac_workflow_text()
    refs = set(re.findall(r"installer/[A-Za-z0-9_.\-/]+", text))
    if "requirements.txt" in text:
        refs.add("requirements.txt")
    # Build OUTPUTS, not inputs: the .dmg is produced by the
    # build, so its absence from the source tree is expected.
    refs = {r for r in refs if not r.endswith(".dmg")}
    assert "installer/vyuk-mac.spec" in refs
    assert "installer/check_mac_pack.py" in refs
    missing = sorted(
        r for r in refs
        if r not in GROUP_A_ASSUMED_PATHS
        and not (ROOT / r).exists())
    assert not missing, f"workflow references missing files: {missing}"
    assumed_used = sorted(
        r for r in GROUP_A_ASSUMED_PATHS if r in refs)
    assert assumed_used == sorted(GROUP_A_ASSUMED_PATHS), (
        "Group A assumed paths must all be referenced by the "
        f"workflow; referenced: {assumed_used}")


def test_windows_workflow_untouched():
    digest = hashlib.sha256(
        WIN_WORKFLOW.read_bytes()).hexdigest()
    assert digest == WIN_WORKFLOW_SHA256, (
        "the Windows workflow changed — the Mac work must not "
        "touch it; if this change is deliberate, update the pin "
        "in this test in the same commit and say why")


# ------------------------------------------------------------------ dmg script

def test_dmg_script_exists_executable_and_parses():
    assert DMG_SCRIPT.is_file()
    assert os.access(DMG_SCRIPT, os.X_OK)
    proc = subprocess.run(["bash", "-n", str(DMG_SCRIPT)],
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_dmg_script_has_space_check_size_gate_and_hdiutil():
    text = DMG_SCRIPT.read_text(encoding="utf-8")
    assert "hdiutil create" in text
    assert "hdiutil verify" in text
    assert "2147483648" in text  # 2 GiB GitHub Releases cap
    assert "1900000000" in text  # 1.9 GB warning line
    assert "df -k" in text  # free-space check before copying
    assert "not enough free disk space" in text


def test_dmg_script_refuses_off_macos():
    # On this Linux box the macOS guard must fire, not a crash.
    proc = subprocess.run(
        ["bash", str(DMG_SCRIPT), "dist/VYUK.app", "out.dmg"],
        capture_output=True, text=True)
    assert proc.returncode != 0
    assert "macOS" in (proc.stdout + proc.stderr)


# ------------------------------------------------------------------ release notes

def test_release_notes_gatekeeper_flow():
    text = RELEASE_NOTES.read_text(encoding="utf-8")
    assert "Open Anyway" in text
    assert "System Settings → Privacy & Security" in text
    assert "about 1 hour" in text
    assert "admin password" in text
    assert "xattr -rd com.apple.quarantine /Applications/VYUK.app" in text


def test_release_notes_not_notarized_honesty():
    text = RELEASE_NOTES.read_text(encoding="utf-8")
    assert "not notarized" in text
    assert "$99" in text
    assert "notarization costs" in text


def test_release_notes_no_admin_password_fallback():
    text = RELEASE_NOTES.read_text(encoding="utf-8")
    assert "no admin password" in text.lower()
    assert "git clone" in text
    assert "python3 main.py" in text


def test_release_notes_states_sizes_and_first_run_downloads():
    text = RELEASE_NOTES.read_text(encoding="utf-8")
    assert "{{DMG_SIZE}}" in text
    assert "{{VERSION}}" in text
    assert "What downloads on first run" in text
    assert "Whisper" in text
    assert "1.1 GB" in text  # on-demand local brain model
    assert "macOS 15" in text
    assert "Intel" in text and "Apple Silicon" in text


def test_release_notes_never_disables_gatekeeper():
    text = RELEASE_NOTES.read_text(encoding="utf-8")
    assert FORBIDDEN_GATEKEEPER_DISABLE not in text
    assert "never turn Gatekeeper" in text


# ------------------------------------------------------------------ whole tree

def test_no_gatekeeper_disable_anywhere_in_tree():
    """The forbidden command must not appear in any doc or code
    in the repo. This file itself is excluded: it holds the one
    literal, in the constant above, so the scan can name it."""
    offenders = []
    skip_dirs = {".git", "__pycache__", ".venv", "node_modules"}
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        if path == Path(__file__).resolve():
            continue
        if any(part in skip_dirs for part in path.parts):
            continue
        if path.suffix.lower() not in {
                ".py", ".md", ".yml", ".yaml", ".sh", ".txt",
                ".iss", ".spec", ".json"}:
            continue
        try:
            content = path.read_text(encoding="utf-8",
                                     errors="ignore")
        except OSError:
            continue
        if FORBIDDEN_GATEKEEPER_DISABLE in content:
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, (
        "Gatekeeper-disable command found in: " + ", ".join(offenders))


# ------------------------------------------------------------------ onboarding

def test_onboarding_mac_page_wired_darwin_only_in_source():
    """The Mac guide page exists, is built only on darwin, sits
    inside the voice step, and is skipped by the choice-only
    (brain-only) flow. Source-level pins so this holds on
    interpreters without Qt; the live-dialog test below proves
    it renders. Merge #7: the old "first in the permissions
    stage" wording and the browser-page anchor are gone — the
    installer cut deleted the permissions stage and the browser
    ask page; the guide is built before the page order is
    assembled instead."""
    pages_src = (ROOT / "gui" / "onboarding_pages.py").read_text(
        encoding="utf-8")
    assert "def _page_mac_first_run" in pages_src
    assert "def mac_first_run_guide_lines" in pages_src
    assert "explain_permission" in pages_src
    for term in ("Microphone", "Screen Recording", "Accessibility",
                 "Gatekeeper", "Open Anyway"):
        assert term in pages_src, f"guide text missing: {term}"

    dlg_src = (ROOT / "gui" / "onboarding.py").read_text(
        encoding="utf-8")
    assert '"_mac_first_run_page"' in dlg_src
    assert 'if sys.platform == "darwin":' in dlg_src
    build_at = dlg_src.index(
        "self._mac_first_run_page = self._page_mac_first_run()")
    order_at = dlg_src.index("self._page_order = [")
    assert build_at < order_at, (
        "the Mac guide page must be built before the page order "
        "is assembled")
    assert "self._mac_first_run_page = None" in dlg_src

    flow_src = (ROOT / "gui" / "onboarding_flow.py").read_text(
        encoding="utf-8")
    assert "self._mac_first_run_page" in flow_src


def test_onboarding_mac_page_has_no_jargon():
    """The guide page must pass the same plain-words bar as the
    ask copy (core/firstopen_optin.JARGON_TERMS)."""
    from core.firstopen_optin import JARGON_TERMS

    pages_src = (ROOT / "gui" / "onboarding_pages.py").read_text(
        encoding="utf-8")
    start = pages_src.index("def mac_first_run_guide_lines")
    end = pages_src.index("class PagesMixin")
    block = pages_src[start:end]
    hits = [t for t in sorted(JARGON_TERMS)
            if re.search(r"\b" + re.escape(t) + r"\b", block,
                         flags=re.IGNORECASE)]
    assert not hits, f"jargon in Mac guide text: {hits}"


# ------------------------------------------------------------------ Qt dialog

_QT = pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def _qt_dialog():
    """Voice-assistant alias + QApplication + backend-cache
    reset, following test_first_run_onboarding /
    test_mac_phase6_permissions. Yields the OnboardingDialog
    class.

    Isolation is TARGETED: the fixture snapshots sys.modules
    and afterwards evicts only the project modules it imported
    (gui.*, voice_assistant.*, core.* added during the
    fixture), restoring everything else exactly. Anything less
    leaks the cached gui modules into the next test file, which
    then reads the facade objects of THIS fixture's alias
    instead of its own — the dual-import trap
    test_first_run_onboarding's docstring warns about (it broke
    10 of its tests in a combined run before this restore was
    added). Anything more breaks the run: evicting third-party
    modules wholesale deletes numpy's C extension from
    sys.modules, and re-importing it fails with "cannot load
    module more than once per process" — so numpy, PySide6,
    pytest and everything else stay put.

    This Linux box has the sounddevice package but no PortAudio
    system library, so `import sounddevice` raises OSError and
    the GUI import chain fails — the same reason the tree's
    other Qt suites stub it at module import. Prefer the real
    library; stub only its import when it cannot load (the
    stub carries the names core/voice/audio.py needs at import
    time; no audio runs in these tests). If Qt still cannot
    import, skip, following the tree's standing
    optional-dependency skips."""
    import types as _types_mod

    snapshot = dict(sys.modules)
    sd_stubbed = False
    try:
        import sounddevice  # noqa: F401
    except Exception:  # noqa: BLE001 — no PortAudio here
        sd = _types_mod.ModuleType("sounddevice")

        class _Stream:  # import-time name only; never opened
            pass

        sd.InputStream = _Stream
        sd.OutputStream = _Stream
        sd.Stream = _Stream
        sd.PortAudioError = type("PortAudioError", (Exception,), {})
        sd.default = _types_mod.SimpleNamespace(
            samplerate=None, device=None, channels=None, dtype=None)
        sys.modules["sounddevice"] = sd
        sd_stubbed = True
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    try:
        from core.platform import reset_backend_cache
        reset_backend_cache()
    except Exception:  # noqa: BLE001 — best-effort isolation
        pass
    try:
        from PySide6.QtWidgets import QApplication as _QA
        app = _QA.instance() or _QA(sys.argv)
        from gui.onboarding import OnboardingDialog as _OD
        yield _OD
    except Exception as exc:  # noqa: BLE001 — Qt unavailable
        pytest.skip(f"Qt unavailable on this interpreter: {exc}")
    finally:
        try:
            from core.platform import reset_backend_cache
            reset_backend_cache()
        except Exception:  # noqa: BLE001 — best-effort isolation
            pass
        # Evict only the project modules this fixture imported
        # (see the docstring: third-party modules stay, or
        # numpy's C extension cannot re-load). Then restore any
        # keys the fixture overwrote, and drop the sounddevice
        # stub if this fixture installed it.
        for key in list(sys.modules):
            if key in snapshot:
                continue
            if key.split(".")[0] in {"gui", "voice_assistant",
                                     "core"}:
                del sys.modules[key]
        sys.modules.update(snapshot)
        if sd_stubbed:
            sys.modules.pop("sounddevice", None)


def _page_text(widget) -> str:
    from PySide6.QtWidgets import QLabel

    texts = [lbl.text() for lbl in widget.findChildren(QLabel)]
    return "\n".join(texts)


def test_mac_guide_page_present_on_darwin_only(_qt_dialog):
    from unittest import mock

    OnboardingDialog = _qt_dialog
    with mock.patch.object(sys, "platform", "darwin"):
        dlg = OnboardingDialog()
        try:
            assert dlg._mac_first_run_page is not None
            assert dlg._mac_first_run_page in dlg._page_order
            # Merge #7: the old "permissions" stage name is gone
            # with the installer's 3-step cut — the guide is an
            # interstitial inside the voice step now, after the
            # mic page and last in the walked order (the browser
            # page it used to anchor against is a deleted None
            # sentinel in installer Phase 4).
            assert dlg._stage_of_page(dlg._mac_first_run_page) == (
                "voice")
            assert dlg._mac_first_run_page in dlg._applicable_pages()
            idx = {w: i for i, w in enumerate(dlg._page_order)}
            assert idx[dlg._mic_page] < idx[dlg._mac_first_run_page]
            assert idx[dlg._mac_first_run_page] == (
                len(dlg._page_order) - 1)
            text = _page_text(dlg._mac_first_run_page)
            for term in ("Microphone", "Screen Recording",
                         "Accessibility", "Gatekeeper", "Open Anyway",
                         "System Settings"):
                assert term in text, f"Mac guide page missing: {term}"
            # Choice-only (brain-only) skips the Mac page, like
            # the other permissions pages.
            choice_only = OnboardingDialog(choice_only=True)
            try:
                assert (choice_only._mac_first_run_page
                        not in choice_only._applicable_pages())
            finally:
                choice_only.deleteLater()
        finally:
            dlg.deleteLater()


def test_mac_guide_page_absent_off_darwin(_qt_dialog):
    OnboardingDialog = _qt_dialog
    assert sys.platform != "darwin"
    dlg = OnboardingDialog()
    try:
        assert dlg._mac_first_run_page is None
        # No page in the flow is the Mac guide page.
        assert dlg._mac_first_run_page not in dlg._page_order
    finally:
        dlg.deleteLater()


def test_mac_guide_lines_share_first_use_text(_qt_dialog):
    """The guide lines are the first-use explanations verbatim
    (core/macos_permissions.explain_permission), not a second
    copy that can drift."""
    from gui.onboarding_pages import mac_first_run_guide_lines
    from voice_assistant.core.macos_permissions import (
        explain_permission)

    lines = mac_first_run_guide_lines()
    joined = "\n".join(lines)
    for key in ("microphone", "screen_recording", "accessibility"):
        assert explain_permission(key) in joined, (
            f"guide line drifted from explain_permission({key!r})")
    assert "Gatekeeper" in joined
    assert "Firewall" in joined
