from __future__ import annotations

import json
import os
import sqlite3
import time

import pytest


def _token(refresh, expiry):
    return json.dumps({
        "token": "access-" + refresh,
        "refresh_token": refresh,
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake-client-id",
        "client_secret": "fake-secret",
        "scopes": [],
        "expiry": expiry,
    })


class _FakeKeyringBackend:
    def __init__(self):
        self.store = {}

    def set_password(self, service, username, secret):
        self.store[(service, username)] = secret

    def get_password(self, service, username):
        return self.store.get((service, username))

    def delete_password(self, service, username):
        if (service, username) not in self.store:
            raise type("PasswordDeleteError", (Exception,), {})(
                "no secret")
        del self.store[(service, username)]


def test_data_dir_migration_resumes_partial_and_never_overwrites(tmp_path):
    from core.config import _migrate_data_dir

    source = tmp_path / "legacy"
    target = tmp_path / "target"
    (source / "nested").mkdir(parents=True)
    (source / "empty").mkdir()
    target.mkdir()
    (source / "partial.txt").write_text("abcdef", encoding="utf-8")
    (source / "nested" / "keep.txt").write_text("keep", encoding="utf-8")
    (source / "mine.txt").write_text("legacy", encoding="utf-8")
    (target / "partial.txt").write_text("abc", encoding="utf-8")
    (target / "mine.txt").write_text("newer", encoding="utf-8")

    assert _migrate_data_dir(target, source) is True
    assert (target / "partial.txt").read_text(encoding="utf-8") == "abcdef"
    assert (target / "nested" / "keep.txt").read_text(
        encoding="utf-8") == "keep"
    assert (target / "mine.txt").read_text(encoding="utf-8") == "newer"
    assert (target / "empty").is_dir()

    (target / "nested" / "keep.txt").unlink()
    assert _migrate_data_dir(target, source) is True
    assert not (target / "nested" / "keep.txt").exists()


def test_data_dir_migration_skips_symlinks(tmp_path):
    from core.config import _migrate_data_dir

    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    source = tmp_path / "legacy"
    source.mkdir()
    (source / "real.txt").write_text("real", encoding="utf-8")
    try:
        (source / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    target = tmp_path / "target"

    assert _migrate_data_dir(target, source) is True
    assert (target / "real.txt").exists()
    assert not (target / "link.txt").exists()


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-32"])
def test_env_legacy_encodings_load_and_survive_write(
        tmp_path, monkeypatch, encoding):
    import core.config as config
    from core import config_env

    root = tmp_path / "root"
    root.mkdir()
    text = "VOICE_NAME=Custom\nASSISTANT_NAME=Café\nOLD_UNKNOWN=keep\n"
    (root / ".env").write_bytes(text.encode(encoding))
    monkeypatch.setattr(config, "PROJECT_ROOT", root)

    assert config_env._read_env_file_dict() == {
        "VOICE_NAME": "Custom",
        "ASSISTANT_NAME": "Café",
        "OLD_UNKNOWN": "keep",
    }
    config_env._write_env({"VOICE_NAME": "Charon"})
    saved = (root / ".env").read_text(encoding="utf-8")
    assert "VOICE_NAME=Charon" in saved
    assert "ASSISTANT_NAME=Café" in saved
    assert "OLD_UNKNOWN=keep" in saved


def test_env_cp1252_and_duplicate_first_value_wins(tmp_path, monkeypatch):
    import core.config as config
    from core import config_env

    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setattr(config, "PROJECT_ROOT", root)
    (root / ".env").write_bytes(
        "ASSISTANT_NAME=Café\n".encode("cp1252"))
    assert config_env._read_env_file_dict()["ASSISTANT_NAME"] == "Café"

    (root / ".env").write_text(
        "VOICE_NAME=Custom\nVOICE_NAME=Aoede\n", encoding="utf-8")
    assert config_env._read_env_file_dict()["VOICE_NAME"] == "Custom"


def test_future_config_version_and_unknown_keys_preserved(
        tmp_path, monkeypatch):
    import core.config as config
    from core import config_env
    from core.config_spec import migrate_stored

    stored = {"VYUK_CONFIG_VERSION": "99", "FUTURE_KEY": "keep"}
    migrated, version = migrate_stored(stored, 99, set())
    assert migrated == stored
    assert version == 99

    root = tmp_path / "root"
    root.mkdir()
    (root / ".env").write_text(
        "VYUK_CONFIG_VERSION=99\nFUTURE_KEY=keep\n", encoding="utf-8")
    monkeypatch.setattr(config, "PROJECT_ROOT", root)
    config_env._write_env({"VOICE_NAME": "Charon"})
    saved = (root / ".env").read_text(encoding="utf-8")
    assert "VYUK_CONFIG_VERSION=99" in saved
    assert "FUTURE_KEY=keep" in saved


def test_updater_legacy_state_resumes_partial_staging(tmp_path):
    from core.health import updater_paths

    legacy = tmp_path / "legacy"
    target = tmp_path / "target"
    (legacy / "update_staging").mkdir(parents=True)
    (target / "update_staging").mkdir(parents=True)
    (legacy / "update_staging" / "staged.json").write_text(
        "{}", encoding="utf-8")
    (legacy / "update_staging" / "payload.bin").write_bytes(b"x" * 10)
    (target / "update_staging" / "staged.json").write_text(
        "{}", encoding="utf-8")
    (target / "update_staging" / "payload.bin").write_bytes(b"x" * 4)
    (legacy / "update_cohorts.json").write_text(
        '{"cohorts": ["early"]}', encoding="utf-8")
    (target / "update_cohorts.json").write_text(
        '{"cohorts": []}', encoding="utf-8")

    assert updater_paths._legacy_migration_complete(
        legacy, target) is False
    copied = updater_paths._migrate_legacy_state(legacy, target)
    assert "update_staging" in copied
    assert (target / "update_staging" / "payload.bin").read_bytes(
    ) == b"x" * 10
    assert not (legacy / "update_staging").exists()
    assert (target / "update_cohorts.json").read_text(
        encoding="utf-8") == '{"cohorts": []}'
    assert updater_paths._legacy_migration_complete(
        legacy, target) is True


def test_control_profile_migration_resumes_partial(tmp_path, monkeypatch):
    from core.desktop import control_files

    legacy = tmp_path / "tree" / "data"
    root = tmp_path / "appdata"
    (legacy / "browser_profile").mkdir(parents=True)
    (root / "browser_profile").mkdir(parents=True)
    (legacy / "activity.log").write_text("abcdef", encoding="utf-8")
    (root / "activity.log").write_text("abc", encoding="utf-8")
    (legacy / "browser_profile" / "prefs").write_text(
        "prefs", encoding="utf-8")
    monkeypatch.setattr(control_files, "_DATA_DIR", legacy)

    control_files._migrate_install_tree_data(root)

    assert (root / "activity.log").read_text(
        encoding="utf-8") == "abcdef"
    assert (root / "browser_profile" / "prefs").read_text(
        encoding="utf-8") == "prefs"


def test_permission_store_adopts_legacy_then_downgrade_edit(
        tmp_path, monkeypatch):
    import core.config as config
    from core import permission_grants

    tree = tmp_path / "tree"
    legacy = tree / "data" / "permission_grants.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text('{"version": 1, "grants": {}, "changes": []}',
                      encoding="utf-8")
    appdata = tmp_path / "appdata"
    monkeypatch.setattr(config, "DATA_DIR", appdata)
    monkeypatch.setattr(
        permission_grants, "__file__",
        str(tree / "core" / "permission_grants.py"))
    permission_grants.clear_path_override()

    path = permission_grants._grants_path()
    assert path == appdata / "permission_grants.json"
    assert path.read_text(encoding="utf-8") == legacy.read_text(
        encoding="utf-8")

    path.write_text('{"version": 1, "grants": {"mic": {}}, "changes": []}',
                    encoding="utf-8")
    future = time.time() + 10
    os.utime(path, (future, future))
    assert permission_grants._grants_path().read_text(
        encoding="utf-8").find("mic") >= 0

    legacy.write_text(
        '{"version": 1, "grants": {"camera": {}}, "changes": []}',
        encoding="utf-8")
    later = future + 10
    os.utime(legacy, (later, later))
    assert "camera" in permission_grants._grants_path().read_text(
        encoding="utf-8")


@pytest.fixture()
def token_store(tmp_path, monkeypatch):
    import core.config as config
    from core.desktop import keyring_store

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    fake = _FakeKeyringBackend()
    keyring_store.set_backend(fake)
    yield tmp_path, fake
    keyring_store.reset_backend()


def test_newer_file_token_wins_over_stale_keyring(token_store):
    from core import google_services_token as token

    data_dir, fake = token_store
    old = _token("old-refresh", "2030-01-01T00:00:00Z")
    new = _token("new-refresh", "2031-01-01T00:00:00Z")
    assert token._keyring_token_write("google_token.json", old)
    (data_dir / "google_token.json").write_text(new, encoding="utf-8")

    assert token._read_token_text() == new
    assert token._keyring_token_read() == new
    assert not (data_dir / "google_token.json").exists()


def test_older_file_token_removed_beside_keyring(token_store):
    from core import google_services_token as token

    data_dir, fake = token_store
    old = _token("old-refresh", "2030-01-01T00:00:00Z")
    new = _token("new-refresh", "2031-01-01T00:00:00Z")
    assert token._keyring_token_write("google_token.json", new)
    (data_dir / "google_token.json").write_text(old, encoding="utf-8")

    assert token._read_token_text() == new
    assert not (data_dir / "google_token.json").exists()


def test_corrupt_legacy_token_file_preserved(token_store):
    from core import google_services_token as token

    data_dir, fake = token_store
    path = data_dir / "google_token.json"
    path.write_text("not a token", encoding="utf-8")

    assert token._read_token_text() == "not a token"
    assert path.read_text(encoding="utf-8") == "not a token"
    assert fake.store == {}


def test_legacy_plaintext_token_migrates_to_keyring(token_store):
    from core import google_services_token as token

    data_dir, fake = token_store
    text = _token("refresh", "2031-01-01T00:00:00Z")
    (data_dir / "google_token.json").write_text(text, encoding="utf-8")

    assert token._read_token_text() == text
    assert token._keyring_token_read() == text
    assert not (data_dir / "google_token.json").exists()


def test_configured_evidence_heals_missing_onboarded_flag():
    from gui.firstrun_g import configured_without_onboarded_flag

    store = {
        "setup/brain_choice": "cloud",
        "firstrun/stage/hello": "done",
        "firstrun/stage/signin": "skipped",
        "firstrun/stage/voice": "done",
        "firstrun/stage/first_task": "open",
    }
    assert configured_without_onboarded_flag(store) is True
    store["firstrun/stage/voice"] = "open"
    assert configured_without_onboarded_flag(store) is False
    store["firstrun/stage/voice"] = "done"
    store["setup/brain_choice"] = ""
    assert configured_without_onboarded_flag(store) is False


def test_profile_migration_never_overwrites_owner_files(tmp_path):
    from core.profiles import perform_migration

    base = tmp_path / "data"
    owner = base / "profiles" / "owner"
    owner.mkdir(parents=True)
    (base / "notes.txt").write_text("loose", encoding="utf-8")
    (owner / "notes.txt").write_text("owner newer", encoding="utf-8")

    result = perform_migration(base, confirm=True)

    assert result["ok"] is False
    assert result["moved"] is False
    assert (base / "notes.txt").read_text(encoding="utf-8") == "loose"
    assert (owner / "notes.txt").read_text(
        encoding="utf-8") == "owner newer"


def test_old_qsettings_ini_types_and_legacy_names(tmp_path):
    from core.config_spec import qsettings_get, qsettings_store
    from core.tokens_gate import migrate_theme_name

    ini = tmp_path / "Nova.ini"
    ini.write_text(
        "[General]\nonboarded=true\ntheme=Indigo Teal\n"
        "sounds_volume=0.25\n", encoding="utf-8")
    store = qsettings_store(str(ini))

    assert qsettings_get("onboarded", settings=store) is True
    assert qsettings_get("sounds_volume", settings=store) == 0.25
    assert migrate_theme_name(
        qsettings_get("theme", settings=store)) == "Cyan"


def test_old_facts_table_migrates_without_losing_fact(tmp_path):
    from core.memory.memory import MemoryStore

    db = tmp_path / "assistant.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE facts (id INTEGER PRIMARY KEY, "
        "category TEXT, key TEXT, value TEXT, "
        "created_at TEXT, updated_at TEXT, "
        "UNIQUE(category, key))")
    conn.execute(
        "INSERT INTO facts VALUES (1, 'user', 'name', 'Aayur', "
        "'2026-01-01', '2026-01-01')")
    conn.commit()
    conn.close()

    store = MemoryStore(db_path=str(db))
    facts = store.get_all_facts()
    assert any(fact.get("value") == "Aayur" for fact in facts)
    conn = sqlite3.connect(db)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(facts)")}
    conn.close()
    assert {"source", "user_pinned"} <= columns
