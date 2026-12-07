"""Mac catch-up M6 — packaging parity (plan §3 M6, §5 M6).

Pins, on Linux only (D-MAC-6 — no Mac exists):

* F-9: the Mac spec stages the slim shape (assets/whisper/ +
  assets/ocr/ only, never the whole assets/ tree) and its datas
  dests mirror the current Windows spec exactly (D-CATCH-3: Mac
  ships the slim shape per platform, it does not wait for the
  Windows slim workflow, which is still not on main).
* F-8: the packaging-drift BASE_COMMIT pin is the catch-up base
  (8820386e), and the Windows installer files differ from it by
  exactly the named M6 F-10 one-line removal — nothing else.
  Merge #7: the installer track (Phases 0–5) now owns
  build-installer.yml (Phase 1 F-0 fix) and vyuk.iss (Phase 1
  privacy/uninstall pages), so those two files are named
  exceptions too — the guard still pins the spec to the one
  line and still fails if any other Windows file changes.
* F-10: the Windows packaging-drift derivation excludes the
  darwin-only hiddenimports (a derivation defect, not a real
  Windows gap — every load site is darwin-gated), and the dead
  "aiohappyeyeballs" entry is gone from the Windows spec.
* Updater vs the new updates track (readable through its Phase
  5 part 1, updates-phase05-builder @ 53948c8): the Mac dispatch
  forwards on_progress / allow_on_unknown_metered and the
  rollback reason instead of dropping them, and a Mac rollback
  round-trips its reason_code with the leaving build read off
  the disk, not the journal's claim.
* The .dmg workflow's assumptions: YAML parses, the slim shape
  is stated, VYUK_REQUIRE_WHISPER=1 guards the freeze, OAuth
  codes are still required, and the Tesseract both-chips gap is
  still documented as an open limitation (not silently fixed).
"""

import json
import plistlib
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
import yaml

TREE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TREE_ROOT))
sys.path.insert(0, str(TREE_ROOT / "tests"))

from test_mac_phase7_spec import _analysis_kwargs, _exec_spec  # noqa: E402
from test_mac_phase7_packaging_drift import BASE_COMMIT  # noqa: E402
from test_packaging_drift import (  # noqa: E402
    DARWIN_ONLY_HIDDENIMPORTS,
    SPEC_EXCLUDED_OPTIONAL,
    derive_dynamic_imports,
    spec_hiddenimports,
)

MAC_SPEC = TREE_ROOT / "installer" / "vyuk-mac.spec"
WIN_SPEC = TREE_ROOT / "installer" / "vyuk.spec"
WORKFLOW = TREE_ROOT / ".github" / "workflows" / "build-mac-dmg.yml"
WINDOWS_FILES = [
    "installer/vyuk.iss",
    "installer/vyuk.spec",
    ".github/workflows/build-installer.yml",
]


# ---------------------------------------------------------------------------
# F-9 — slim spec datas
# ---------------------------------------------------------------------------


def test_mac_spec_is_slim_and_mirrors_windows_dests():
    mac = _exec_spec(MAC_SPEC)
    win = _exec_spec(WIN_SPEC)
    mac_datas = _analysis_kwargs(mac)["datas"]
    win_datas = _analysis_kwargs(win)["datas"]
    mac_sources = [s for s, _d in mac_datas]
    # Never the whole assets/ tree: every assets source is one of
    # the two slim subdirs. (In this cell assets/whisper/ is not
    # staged, so only assets/ocr appears — on the runner, with
    # Whisper staged, assets/whisper appears on both sides.)
    assets_root = str(TREE_ROOT / "assets")
    assert not any(s == assets_root for s in mac_sources), (
        "Mac spec still stages the whole assets/ tree (F-9)")
    for src in mac_sources:
        if src == assets_root or src.startswith(assets_root + "/"):
            assert src.startswith(assets_root + "/whisper") \
                or src.startswith(assets_root + "/ocr"), (
                f"unexpected Mac assets source: {src}")
    mac_dests = [d for _s, d in mac_datas]
    win_dests = [d for _s, d in win_datas]
    assert mac_dests == win_dests, (
        f"Mac datas dests {mac_dests} != Windows {win_dests}")


def test_mac_spec_whisper_require_fails_loudly_without_snapshot():
    # No Whisper snapshot is staged in this cell, so
    # VYUK_REQUIRE_WHISPER=1 must fail the freeze loudly —
    # the same gate as the Windows spec.
    with pytest.raises(SystemExit):
        _exec_spec(MAC_SPEC, environ={"VYUK_REQUIRE_WHISPER": "1"})


# ---------------------------------------------------------------------------
# F-8 — BASE_COMMIT pin + the one named Windows-file exception
# ---------------------------------------------------------------------------


def test_f8_base_commit_is_catchup_base_and_windows_files_match():
    assert BASE_COMMIT == "8820386e", (
        f"BASE_COMMIT pin is {BASE_COMMIT!r}, expected the "
        "catch-up base 8820386e (merge #4)")
    proc = subprocess.run(
        ["git", "rev-parse", "--git-dir"], cwd=TREE_ROOT,
        capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        pytest.skip("not a git checkout — cannot compare against base")
    proc = subprocess.run(
        ["git", "cat-file", "-e", BASE_COMMIT], cwd=TREE_ROOT,
        capture_output=True, timeout=30)
    if proc.returncode != 0:
        pytest.skip(f"base commit {BASE_COMMIT} not present")
    proc = subprocess.run(
        ["git", "diff", "--name-only", BASE_COMMIT, "--", *WINDOWS_FILES],
        cwd=TREE_ROOT, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    changed = [line for line in proc.stdout.splitlines() if line.strip()]
    # Merge #7: the installer track owns build-installer.yml and
    # vyuk.iss now (Phase 1), so they join the spec as named
    # exceptions — the guard still fails on any other file.
    assert set(changed) <= {
        "installer/vyuk.spec",
        "installer/vyuk.iss",
        ".github/workflows/build-installer.yml",
    }, (
        f"Windows installer files differ from {BASE_COMMIT} beyond "
        f"the named M6 F-10 exception + merge #7 installer files: "
        f"{changed}")
    if "installer/vyuk.spec" not in changed:
        return
    proc = subprocess.run(
        ["git", "diff", "-U0", BASE_COMMIT, "--", "installer/vyuk.spec"],
        cwd=TREE_ROOT, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    content = [line for line in proc.stdout.splitlines()
               if (line.startswith("+") and not line.startswith("+++"))
               or (line.startswith("-") and not line.startswith("---"))]
    assert content == ['-        "aiohappyeyeballs",'], (
        "installer/vyuk.spec differs by more than the named M6 "
        f"F-10 one-line removal: {content}")


# ---------------------------------------------------------------------------
# F-10 — derivation excludes darwin-only; dead entry gone
# ---------------------------------------------------------------------------


def test_f10_derived_minus_darwin_only_matches_windows_spec():
    derived = (derive_dynamic_imports(TREE_ROOT)
               - SPEC_EXCLUDED_OPTIONAL - DARWIN_ONLY_HIDDENIMPORTS)
    have = spec_hiddenimports(WIN_SPEC)
    assert derived == have, (
        f"missing from spec: {sorted(derived - have)}; "
        f"dead in spec: {sorted(have - derived)}")


def test_f10_darwin_only_set_is_the_documented_seven():
    assert DARWIN_ONLY_HIDDENIMPORTS == {
        "AVFoundation", "AppKit", "ApplicationServices", "CoreAudio",
        "CoreFoundation", "Quartz",
        "voice_assistant.core.macos_permissions",
    }


def test_f10_mac_spec_still_carries_the_darwin_only_modules():
    stubs = _exec_spec(MAC_SPEC)
    have = set(_analysis_kwargs(stubs)["hiddenimports"])
    for name in DARWIN_ONLY_HIDDENIMPORTS | {"objc", "Foundation"}:
        assert name in have, f"Mac spec lost {name}"
    assert "aiohappyeyeballs" not in have
    assert "pymonctl" not in have and "pywinctl" not in have


# ---------------------------------------------------------------------------
# Updater vs the new updates track — dispatch forwarding
# ---------------------------------------------------------------------------


def _fake_darwin_frozen():
    """Context managers faking a frozen macOS run for the
    updater dispatch (sys.platform + sys.frozen)."""
    return (mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(sys, "frozen", True, create=True))


def test_updater_download_forwards_progress_and_metered_confirm(tmp_path):
    from core.health import updater, updater_mac

    calls = {}

    def fake_stage(info, extract=None, staging_dir=None,
                   on_progress=None, allow_on_unknown_metered=False):
        calls["on_progress"] = on_progress
        calls["allow"] = allow_on_unknown_metered
        return {"state": "staged"}

    marker = object()

    def fake_dispatch(info, on_progress=None,
                      allow_on_unknown_metered=False):
        calls["dispatch_progress"] = on_progress
        calls["dispatch_allow"] = allow_on_unknown_metered
        return {"state": "staged", "marker": marker}

    p1, p2 = _fake_darwin_frozen()
    with p1, p2, mock.patch.object(
            updater_mac, "_download_and_stage", fake_stage):
        out = updater_mac.download_and_stage_mac(
            {"version": "6.4.0"}, data_dir=tmp_path,
            on_progress="cb", allow_on_unknown_metered=True)
        assert out == {"state": "staged"}
        assert calls["on_progress"] == "cb"
        assert calls["allow"] is True
    p1, p2 = _fake_darwin_frozen()
    with p1, p2, mock.patch.object(
            updater_mac, "download_and_stage_mac", fake_dispatch):
        out = updater.download_and_stage(
            {"version": "6.4.0"}, on_progress="cb",
            allow_on_unknown_metered=True)
        assert out["marker"] is marker
        assert calls["dispatch_progress"] == "cb"
        assert calls["dispatch_allow"] is True


def test_updater_download_still_works_with_old_stage_signature(tmp_path):
    # The shared stage on this tree predates on_progress /
    # allow_on_unknown_metered: the Mac side must not TypeError
    # when the pipeline takes neither (the _stage_kwargs seam).
    from core.health import updater_mac

    def old_stage(info, extract=None, staging_dir=None):
        return {"state": "staged"}

    with mock.patch.object(updater_mac, "_download_and_stage", old_stage):
        out = updater_mac.download_and_stage_mac(
            {"version": "6.4.0"}, data_dir=tmp_path,
            on_progress="cb", allow_on_unknown_metered=True)
    assert out == {"state": "staged"}


def test_updater_rollback_forwards_reason():
    from core.health import updater, updater_mac

    seen = {}

    def fake_rollback(reason="user_requested"):
        seen["reason"] = reason
        return {"state": "rollback_pending", "reason_code": reason}

    p1, p2 = _fake_darwin_frozen()
    with p1, p2, mock.patch.object(
            updater_mac, "rollback_to_previous_mac", fake_rollback):
        out = updater.rollback_to_previous(reason="revoked")
        assert out["reason_code"] == "revoked"
        assert seen["reason"] == "revoked"
        out = updater.rollback_to_previous()
        assert out["reason_code"] == "user_requested"


def _write_bundle(path: Path, version: str) -> Path:
    contents = path / "Contents"
    contents.mkdir(parents=True)
    with open(contents / "Info.plist", "wb") as fh:
        plistlib.dump({"CFBundleShortVersionString": version}, fh)
    return path


def test_mac_rollback_reason_roundtrip(tmp_path):
    from core.health import updater_mac

    install_dir = tmp_path / "Applications"
    install_dir.mkdir()
    # The installed bundle deliberately reports 6.4.0 while the
    # process VERSION is 6.3.0: that disagreement is the point —
    # the rollback must report the build it actually left (read
    # off the moved-aside bundle's Info.plist), not the
    # journal's from_version claim (VERSION, 6.3.0).
    current = _write_bundle(install_dir / "VYUK.app", "6.4.0")
    backup_root = tmp_path / "update_backup" / "6.2.0"
    _write_bundle(backup_root / "VYUK.app", "6.2.0")
    req = updater_mac.rollback_to_previous_mac(
        bundle=current, data_dir=tmp_path, reason="revoked")
    assert req["state"] == "rollback_pending"
    assert req["reason_code"] == "revoked"
    journal = json.loads(
        (tmp_path / "update_apply.json").read_text(encoding="utf-8"))
    assert journal["reason_code"] == "revoked"
    assert journal["phase"] == "rollback_requested"
    done = updater_mac.apply_staged_mac(bundle=current, data_dir=tmp_path)
    assert done["state"] == "rolled_back"
    assert done["reason_code"] == "revoked"
    assert done["version"] == "6.2.0"
    # The build left is read off the moved-aside bundle's
    # Info.plist, not the journal's from_version claim.
    assert done["from"] == "6.4.0"
    with open(current / "Contents" / "Info.plist", "rb") as fh:
        assert plistlib.load(fh)["CFBundleShortVersionString"] == "6.2.0"


def test_mac_rollback_unknown_reason_reads_as_user_requested(tmp_path):
    from core.health import updater_mac

    install_dir = tmp_path / "Applications"
    install_dir.mkdir()
    current = _write_bundle(install_dir / "VYUK.app", "6.4.0")
    backup_root = tmp_path / "update_backup" / "6.2.0"
    _write_bundle(backup_root / "VYUK.app", "6.2.0")
    req = updater_mac.rollback_to_previous_mac(
        bundle=current, data_dir=tmp_path, reason="bogus-code")
    assert req["state"] == "rollback_pending"
    assert req["reason_code"] == "user_requested"


# ---------------------------------------------------------------------------
# Workflow assumptions + Tesseract both-chips (still open, documented)
# ---------------------------------------------------------------------------


def test_workflow_assumptions():
    text = WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    assert data["jobs"]["build"]["runs-on"] == "macos-15"
    assert "VYUK_REQUIRE_WHISPER" in text
    assert "VYUK_REQUIRE_OAUTH_CODES" in text
    assert "installer/check_oauth_codes.py --require" in text
    assert "installer/check_mac_pack.py --require --verify-sha" in text
    assert "installer/build_host_launcher_mac.sh" in text
    # Slim shape is stated, not the old whole-assets shape.
    assert "assets/whisper/ + assets/ocr/ only" in text
    assert "same datas shape as the\n#     Windows spec (assets/," not in text
    # Tesseract both-chips is MERGED in the workflow (Mac
    # installer Phase 1): the arm64 Homebrew bottle lipo'd
    # with the conda-forge osx-64 slice. The old OPEN
    # LIMITATION paragraph must not silently reappear, and the
    # merge must not silently disappear — either regression
    # fails here.
    assert "OPEN LIMITATION" not in text
    assert "runner-arch binary" not in text
    assert "conda-forge" in text
    assert "micromamba" in text
    assert "--platform=osx-64" in text
    assert "lipo -create" in text


def test_mac_fatten_step_and_pins():
    """Run #4: the freeze refuses thin extensions under universal2.

    The workflow must fatten site-packages BEFORE the freeze (a new
    step, 19 steps total), and cryptography must be pinned to the last
    universal2 macOS wheel on darwin only — 49+ ships arm64-only
    wheels, so no fattening step could fix it. Run #5 decisions
    (owner delegation, locked 2026-12-07): onnxruntime is pinned
    darwin-only to 1.23.0 (last version with an x86_64 macOS wheel),
    and llama-cpp-python's x86_64 slice is built under Rosetta in a
    step BEFORE the fatten step, which consumes it via --intel-prefix.
    """
    text = WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    assert len(data["jobs"]["build"]["steps"]) == 19
    assert "Fatten site-packages for universal2" in text
    assert "installer/fatten_mac_sitepackages.py" in text
    assert (
        text.index("installer/fatten_mac_sitepackages.py")
        < text.index("pyinstaller --noconfirm --clean installer/vyuk-mac.spec")
    )
    assert (
        text.index("Install dependencies + PyInstaller")
        < text.index("installer/fatten_mac_sitepackages.py")
    )
    # Decision B: the Rosetta build runs after the deps install and
    # before the fatten step, which lipo's from its --intel-prefix.
    assert "Build llama-cpp-python x86_64 slice under Rosetta" in text
    assert "arch -x86_64" in text
    assert "softwareupdate --install-rosetta" in text
    assert "--intel-prefix .intel-llama" in text
    # Run #9: the Rosetta build links against Homebrew's arm64-only
    # OpenSSL (headers pass, libs cannot link x86_64) — the build
    # must disable it, or the link fails with undefined X509
    # symbols. The flag rides on the Rosetta pip invocation only.
    assert 'CMAKE_ARGS="-DLLAMA_OPENSSL=OFF"' in text
    assert (
        text.index('CMAKE_ARGS="-DLLAMA_OPENSSL=OFF"')
        < text.index("installer/fatten_mac_sitepackages.py")
    )
    assert (
        text.index("Install dependencies + PyInstaller")
        < text.index("Build llama-cpp-python x86_64 slice under Rosetta")
        < text.index("installer/fatten_mac_sitepackages.py")
    )
    requirements = (TREE_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert 'cryptography>=42.0.0; sys_platform != "darwin"' in requirements
    assert 'cryptography==48.0.0; sys_platform == "darwin"' in requirements
    # Decision A: onnxruntime darwin-only pin to the last Intel wheel.
    assert 'onnxruntime>=1.31.0; sys_platform != "darwin"' in requirements
    assert 'onnxruntime==1.23.0; sys_platform == "darwin"' in requirements


def test_check_mac_pack_lipo_gate_is_darwin_only():
    text = (TREE_ROOT / "installer" / "check_mac_pack.py"
            ).read_text(encoding="utf-8")
    assert 'if sys.platform == "darwin":' in text
    assert '"arm64" not in arches or "x86_64" not in arches' in text
