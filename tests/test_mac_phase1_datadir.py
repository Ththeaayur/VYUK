"""Mac Phase 1 — frozen DATA_DIR resolution, migration, and the
6 tree-relative writers (tests/test_mac_phase1_datadir.py).

Hermetic by construction: every test that touches the filesystem
uses tmp_path only. Platform / frozen / HOME / LOCALAPPDATA are
monkeypatched — the real ~/Library, %LOCALAPPDATA% and the real
worktree data/ are never written. Resolver functions are called
directly (they read sys.platform / sys.frozen at call time), so
no module re-import is needed.
"""

import sys

import pytest

from core import config as config_mod
from core.config import (
    DATA_DIR,
    PROJECT_ROOT,
    _ensure_writable,
    _frozen_app_data_dir,
    _migrate_data_dir,
    _resolve_data_dir,
)


def _freeze(monkeypatch, platform, home=None, localappdata=None):
    """Pretend to be a frozen build on `platform`."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    if home is not None:
        monkeypatch.setenv("HOME", str(home))
    if localappdata is None:
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
    else:
        monkeypatch.setenv("LOCALAPPDATA", str(localappdata))


# -- frozen-path resolution -------------------------------------------

def test_frozen_path_nonfrozen_is_none(monkeypatch):
    """Source/dev/test runs: no frozen dir, whatever the platform."""
    monkeypatch.delattr(sys, "frozen", raising=False)
    for platform in ("darwin", "win32", "linux"):
        monkeypatch.setattr(sys, "platform", platform)
        assert _frozen_app_data_dir() is None


def test_frozen_path_windows_uses_localappdata(monkeypatch, tmp_path):
    local = tmp_path / "LocalAppData"
    _freeze(monkeypatch, "win32", localappdata=local)
    assert _frozen_app_data_dir() == local / "VYUK" / "data"


def test_frozen_path_windows_no_localappdata_falls_back(monkeypatch, tmp_path):
    _freeze(monkeypatch, "win32", home=tmp_path)
    assert _frozen_app_data_dir() == (
        tmp_path / "AppData" / "Local" / "VYUK" / "data"
    )


def test_frozen_path_darwin(monkeypatch, tmp_path):
    _freeze(monkeypatch, "darwin", home=tmp_path)
    assert _frozen_app_data_dir() == (
        tmp_path / "Library" / "Application Support" / "VYUK" / "data"
    )


def test_frozen_path_linux(monkeypatch, tmp_path):
    _freeze(monkeypatch, "linux", home=tmp_path)
    assert _frozen_app_data_dir() == tmp_path / ".local" / "share" / "VYUK" / "data"


def test_frozen_path_other_unix_uses_xdg_style(monkeypatch, tmp_path):
    _freeze(monkeypatch, "freebsd13", home=tmp_path)
    assert _frozen_app_data_dir() == tmp_path / ".local" / "share" / "VYUK" / "data"


def test_resolve_nonfrozen_is_project_data():
    """Non-frozen DATA_DIR is unchanged: PROJECT_ROOT/data."""
    assert _resolve_data_dir() == PROJECT_ROOT / "data"
    assert DATA_DIR == PROJECT_ROOT / "data"


# -- migration ----------------------------------------------------------

def _write_legacy(root):
    (root / "nested").mkdir(parents=True)
    (root / "plans.json").write_text('[{"name": "x"}]', encoding="utf-8")
    (root / "nested" / "keep.txt").write_text("keep", encoding="utf-8")


def test_migrate_copies_nested_and_keeps_source(tmp_path):
    source = tmp_path / "legacy" / "data"
    target = tmp_path / "target" / "data"
    _write_legacy(source)
    assert _migrate_data_dir(target, source) is True
    assert (target / "plans.json").read_text(encoding="utf-8") == '[{"name": "x"}]'
    assert (target / "nested" / "keep.txt").read_text(encoding="utf-8") == "keep"
    # Copy, never move: the source is untouched.
    assert (source / "plans.json").exists()
    assert (source / "nested" / "keep.txt").exists()


def test_migrate_skips_missing_or_empty_source(tmp_path):
    target = tmp_path / "target"
    assert _migrate_data_dir(target, tmp_path / "nope") is False
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _migrate_data_dir(target, empty) is False
    assert not target.exists()


def test_migrate_merges_into_populated_target(tmp_path):
    source = tmp_path / "legacy"
    target = tmp_path / "target"
    _write_legacy(source)
    target.mkdir()
    (target / "mine.txt").write_text("mine", encoding="utf-8")
    assert _migrate_data_dir(target, source) is True
    assert (target / "mine.txt").read_text(encoding="utf-8") == "mine"
    assert (target / "plans.json").exists()
    (target / "plans.json").unlink()
    assert _migrate_data_dir(target, source) is True
    assert not (target / "plans.json").exists()


def test_migrate_target_is_file_fails_loudly(tmp_path):
    source = tmp_path / "legacy"
    _write_legacy(source)
    target = tmp_path / "target"
    target.write_text("not a dir", encoding="utf-8")
    with pytest.raises(RuntimeError) as excinfo:
        _migrate_data_dir(target, source)
    assert "cannot migrate" in str(excinfo.value)
    assert str(target) in str(excinfo.value)


def test_resolve_frozen_migrates_exe_adjacent_data(monkeypatch, tmp_path):
    """Frozen Linux run: exe-adjacent data/ is copied to the target."""
    fake_bin = tmp_path / "bin"
    fake_exe = fake_bin / "vyuk"
    fake_bin.mkdir()
    _write_legacy(fake_bin / "data")
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    _freeze(monkeypatch, "linux", home=tmp_path / "home")
    target = tmp_path / "home" / ".local" / "share" / "VYUK" / "data"
    assert _resolve_data_dir() == target
    assert (target / "plans.json").read_text(encoding="utf-8") == '[{"name": "x"}]'
    assert (target / "nested" / "keep.txt").exists()
    # Source left in place.
    assert (fake_bin / "data" / "plans.json").exists()


def test_resolve_frozen_no_legacy_creates_empty_target(monkeypatch, tmp_path):
    _freeze(monkeypatch, "linux", home=tmp_path / "home")
    monkeypatch.setattr(config_mod, "_legacy_data_candidates", lambda: [])
    target = tmp_path / "home" / ".local" / "share" / "VYUK" / "data"
    assert _resolve_data_dir() == target
    assert target.is_dir()
    assert list(target.iterdir()) == []


def test_resolve_frozen_populated_target_never_overwritten(monkeypatch, tmp_path):
    _freeze(monkeypatch, "linux", home=tmp_path / "home")
    monkeypatch.setattr(config_mod, "_legacy_data_candidates", lambda: [])
    target = tmp_path / "home" / ".local" / "share" / "VYUK" / "data"
    target.mkdir(parents=True)
    (target / "mine.txt").write_text("mine", encoding="utf-8")
    assert _resolve_data_dir() == target
    assert (target / "mine.txt").read_text(encoding="utf-8") == "mine"


# -- fail loudly, never silently write elsewhere -----------------------

def test_resolve_frozen_blocked_target_fails_loudly(monkeypatch, tmp_path):
    """A file where the target tree should be: loud RuntimeError
    naming the target — never a silent write into the bundle."""
    home = tmp_path / "home"
    blocker = home / "Library" / "Application Support" / "VYUK"
    blocker.parent.mkdir(parents=True)
    blocker.write_text("not a dir", encoding="utf-8")
    monkeypatch.setattr(config_mod, "_legacy_data_candidates", lambda: [])
    _freeze(monkeypatch, "darwin", home=home)
    target = home / "Library" / "Application Support" / "VYUK" / "data"
    with pytest.raises(RuntimeError) as excinfo:
        _resolve_data_dir()
    assert "cannot create" in str(excinfo.value)
    assert str(target) in str(excinfo.value)


def test_ensure_writable_blocked_path_fails_loudly(tmp_path):
    """The writability probe fails loudly when the target cannot
    take a file (here: the target sits under a regular file)."""
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir", encoding="utf-8")
    target = blocker / "data"
    with pytest.raises(RuntimeError) as excinfo:
        _ensure_writable(target)
    assert "cannot write" in str(excinfo.value)
    assert str(target) in str(excinfo.value)


def test_ensure_writable_ok(tmp_path):
    target = tmp_path / "data"
    target.mkdir()
    _ensure_writable(target)
    assert list(target.iterdir()) == []  # Probe file is removed again.


# -- the 6 writers resolve under DATA_DIR ------------------------------

def test_planner_storage_under_data_dir():
    from core.brain import planner_storage

    assert planner_storage._DATA_DIR == DATA_DIR
    assert planner_storage._PLANS_PATH == DATA_DIR / "plans.json"
    assert planner_storage._ROUTINES_PATH == DATA_DIR / "routines.json"


def test_routine_scheduler_under_data_dir():
    from core.brain import routine_scheduler

    assert routine_scheduler._DATA_DIR == DATA_DIR
    assert routine_scheduler._STATE_PATH == DATA_DIR / "routine_state.json"


def test_browser_session_under_data_dir():
    from core.desktop import browser_session

    assert browser_session._DATA_DIR == DATA_DIR
    assert browser_session._ACTIVITY_LOG_PATH == DATA_DIR / "activity.log"


def test_control_base_under_data_dir():
    from core.desktop import control_base

    assert control_base._DATA_DIR == DATA_DIR


def test_job_scheduler_under_data_dir():
    from core.desktop import job_scheduler

    assert job_scheduler._DATA_DIR == DATA_DIR
    assert job_scheduler._DEFAULT_STORE_PATH == (
        DATA_DIR / "scheduled_jobs.sqlite3"
    )


def test_plugin_loader_under_data_dir():
    from core import plugin_loader

    assert plugin_loader.DATA_DIR == DATA_DIR
    assert plugin_loader._user_trust_store_path() == (
        DATA_DIR / "user_trusted_plugins.json"
    )
