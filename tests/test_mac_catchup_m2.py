"""Mac catch-up M2 — new-tools audit: the Mac legs and refusals M2 added.

Headless, on Linux with the darwin override — no real Mac exists
(D-MAC-6), so every live Mac run stays UNVERIFIED; these tests prove
the SHAPE: the Mac leg runs the right macOS command, the refusal
names macOS and the reason, and Windows behaviour is unchanged.

Covers: Phone Link D-CATCH-2 refusals, WhatsApp Voice Access Mac
guidance, phase21 `open` legs + Image Capture scan refusal, Spotify
darwin legs, pc_fixer Mac human steps, backup Trash wording, and
the DATA_DIR store-path fixes (daily_count / scheduled_agents /
morning_briefing).
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import backup as backup_mod  # noqa: E402
from core import daily_count as daily_count_mod  # noqa: E402
from core import morning_briefing as briefing_mod  # noqa: E402
from core import music_player_spotify as spotify_mod  # noqa: E402
from core import pc_fixer as pc_fixer_mod  # noqa: E402
from core import phase21_tools as p21  # noqa: E402
from core import phone_link as phone_link_mod  # noqa: E402
from core import scheduled_agents as sched_mod  # noqa: E402
# Pre-imported: default_wifi_rungs() imports these lazily, and
# importing urllib.request under a faked darwin platform fails on
# Linux (stdlib's macOS proxy path needs _scproxy). Importing them
# here, under the real platform, keeps the lazy import a cache hit.
from core import senses_wifi as _senses_wifi  # noqa: E402, F401
from core import skills_network_wifi_net as _wifi_net  # noqa: E402, F401
from core import social_send as social_send_mod  # noqa: E402
from core.config import DATA_DIR  # noqa: E402


@pytest.fixture
def darwin(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    return monkeypatch


class _FakePhoneLinkDriver:
    """Phone Link driver that reports the app absent, as the real
    driver does off Windows."""

    def app_present(self):
        return False, "Phone Link is a Windows app — this system is not Windows"

    def phone_paired(self):
        return None, "pairing can only be read from the Phone Link app itself"

    def bluetooth_on(self):
        return False, "Bluetooth cannot be checked — this system is not Windows"

    def calls_permission_on(self):
        return None, "calls permission can only be read from the app"

    def messages_permission_on(self):
        return None, "messages permission can only be read from the app"

    def read_call_state(self):
        return {"state": "unknown", "detail": "no app to read from"}


# ---------------------------------------------------------------------------
# D-CATCH-2: Phone Link honest refusal on macOS
# ---------------------------------------------------------------------------

def test_phone_link_preconditions_mac_sentence(darwin):
    checks = phone_link_mod.check_phone_link_preconditions(
        driver=_FakePhoneLinkDriver())
    app = next(c for c in checks if c["check"] == "app_present")
    assert app["status"] == "fail"
    assert "Windows-only" in app["fix"]
    assert "Microsoft Store" not in app["fix"]
    assert "macOS" in app["detail"]


def test_phone_link_preconditions_linux_keeps_windows_fix(monkeypatch):
    # No darwin override on Linux: the Windows fix still applies.
    monkeypatch.setattr(sys, "platform", "linux")
    checks = phone_link_mod.check_phone_link_preconditions(
        driver=_FakePhoneLinkDriver())
    app = next(c for c in checks if c["check"] == "app_present")
    assert app["status"] == "fail"
    assert "Microsoft Store" in app["fix"]


def test_phone_link_status_message_mac_sentence(darwin):
    msg = phone_link_mod.phone_link_status_message(
        driver=_FakePhoneLinkDriver(), store=object())
    assert "Windows-only" in msg
    assert "Microsoft Store" not in msg
    assert "no Phone Link call state to read on this Mac" in msg


# ---------------------------------------------------------------------------
# WhatsApp: Voice Access guidance is Mac-shaped, not Windows setup
# ---------------------------------------------------------------------------

def test_voice_access_status_mac_guidance():
    va = social_send_mod.voice_access_status(
        reader=lambda _key, _value: "not-windows")
    assert va["state"] == "unknown"
    assert "not Windows" in va["reason"]
    assert "Settings → Accessibility → Speech → Voice Access" not in va["guidance"]
    assert "send it" in va["guidance"]


# ---------------------------------------------------------------------------
# phase21: macOS `open` legs + Image Capture scan refusal
# ---------------------------------------------------------------------------

def _fake_run_ok(cmd, **kwargs):
    class _Proc:
        returncode = 0
        stderr = ""
    return _Proc()


def test_launch_app_darwin_uses_open_a(darwin, monkeypatch):
    monkeypatch.setattr(p21, "_PHASE21_INJECT", {})
    seen = {}

    def _fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        return _fake_run_ok(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert p21._launch_app("Safari") == "Launched Safari."
    assert seen["cmd"] == ["open", "-a", "Safari"]


def test_open_file_darwin_uses_open(darwin, monkeypatch, tmp_path):
    monkeypatch.setattr(p21, "_PHASE21_INJECT", {})
    target = tmp_path / "deck.key"
    target.write_text("x")
    seen = {}

    def _fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        return _fake_run_ok(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert p21._open_file(str(target)) == "Opened %s." % target
    assert seen["cmd"] == ["open", str(target)]


def test_open_file_darwin_failure_keeps_contract(darwin, monkeypatch):
    monkeypatch.setattr(p21, "_PHASE21_INJECT", {})

    class _Proc:
        returncode = 1
        stderr = "The file does not exist."

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc())
    msg = p21._open_file("/no/such/file.key")
    assert msg.startswith("Could not open")


def test_scan_page_darwin_names_image_capture(darwin, monkeypatch):
    monkeypatch.setattr(p21, "_PHASE21_INJECT", {})
    msg = p21.scan_page_handler()
    assert "Image Capture" in msg
    assert "Windows PC" not in msg


# ---------------------------------------------------------------------------
# Spotify: darwin legs
# ---------------------------------------------------------------------------

def test_launch_spotify_darwin_uses_open(darwin, monkeypatch):
    seen = {}

    def _fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        return _fake_run_ok(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert spotify_mod._launch_spotify("spotify:track:abc") is True
    assert seen["cmd"] == ["open", "spotify:track:abc"]


def test_spotify_installed_darwin_checks_applications(darwin, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _name: None)
    orig_is_dir = Path.is_dir

    def _is_dir(self):
        if str(self) == "/Applications/Spotify.app":
            return True
        return orig_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", _is_dir)
    assert spotify_mod._spotify_installed() is True


def test_spotify_installed_darwin_absent_is_false(darwin, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _name: None)
    # /Applications/Spotify.app does not exist on this Linux box.
    assert spotify_mod._spotify_installed() is False


# ---------------------------------------------------------------------------
# pc_fixer: Mac human steps
# ---------------------------------------------------------------------------

def test_pc_fixer_disk_human_step_mac(darwin):
    ladder = pc_fixer_mod.default_disk_rungs(root="home")
    health = next(r for r in ladder if r["name"] == "disk health")
    assert "Disk Utility" in health["human"]["next_step"]
    assert "First Aid" in health["human"]["next_step"]
    assert "chkdsk" not in health["human"]["next_step"]


def test_pc_fixer_wifi_human_step_mac(darwin):
    ladder = pc_fixer_mod.default_wifi_rungs()
    adapter = next(r for r in ladder if r["name"] == "Wi-Fi adapter")
    assert "System Settings" in adapter["human"]["next_step"]
    assert "Device Manager" not in adapter["human"]["next_step"]


def test_pc_fixer_disk_human_step_windows_unchanged(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    ladder = pc_fixer_mod.default_disk_rungs(root="home")
    health = next(r for r in ladder if r["name"] == "disk health")
    assert "chkdsk C: /f" in health["human"]["next_step"]


# ---------------------------------------------------------------------------
# backup: Trash wording on macOS
# ---------------------------------------------------------------------------

def test_restore_deleted_file_mac_names_trash(darwin):
    msg = backup_mod.restore_deleted_file("notes.txt")
    assert "Trash" in msg
    assert "Put Back" in msg
    assert "Recycle Bin is a Windows feature" not in msg


# ---------------------------------------------------------------------------
# Store paths: DATA_DIR, not tree-relative data/
# ---------------------------------------------------------------------------

def test_daily_count_paths_use_data_dir():
    assert daily_count_mod.default_store_path() == DATA_DIR / "daily_count.json"
    assert daily_count_mod.default_activity_path() == DATA_DIR / "activity.log"


def test_scheduled_agents_data_dir_is_config_data_dir():
    assert Path(sched_mod._DATA_DIR) == Path(DATA_DIR)


def test_morning_briefing_data_dir_is_config_data_dir():
    assert briefing_mod._data_dir() == Path(DATA_DIR)
