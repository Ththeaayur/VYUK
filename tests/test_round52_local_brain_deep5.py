import hashlib
import json
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from core import vision_backend as vision
from core.voice import local_assets_diagnose_pack as diag
from core.voice import local_assets_kokoro as kokoro
from core.voice import local_assets_piperwake as piperwake
from core.voice import local_assets_progress as prog
from core.voice import local_assets_proxy as proxy
from core.voice import local_assets_vlm as vlm
from core.voice import local_assets_whisper as whisper


def test_consent_future_oversized_and_symlink_records_ask_again(
        tmp_path, monkeypatch):
    path = tmp_path / "brain_download_consent.json"
    monkeypatch.setattr(prog, "_brain_consent_path", lambda: path)
    future = (date.today() + timedelta(days=30)).isoformat()
    path.write_text(json.dumps(
        {"decision": "accepted", "date": future}), encoding="utf-8")
    assert prog.brain_consent_status() == "needed"
    path.write_text(json.dumps(
        {"decision": "accepted", "date": date.today().isoformat(),
         "pad": "x" * 100000}), encoding="utf-8")
    assert prog.brain_consent_status() == "needed"
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps(
        {"decision": "accepted", "date": date.today().isoformat()}),
        encoding="utf-8")
    path.unlink()
    path.symlink_to(target)
    assert prog.brain_consent_status() == "needed"


def test_remove_pack_clears_consent_even_when_nothing_to_remove(
        tmp_path, monkeypatch):
    monkeypatch.setattr(diag, "MODELS_DIR", tmp_path / "models")
    monkeypatch.setattr(diag, "KOKORO_DIR", tmp_path / "kokoro")
    monkeypatch.setattr(diag, "WAKE_DIR", tmp_path / "vosk")
    monkeypatch.setattr(diag, "bundled_assets_dir", lambda: None)
    cleared = []
    monkeypatch.setattr(
        diag._prog, "clear_brain_consent",
        lambda: cleared.append(True))
    assert "Nothing to remove" in diag.remove_offline_pack()
    assert cleared == [True]


def test_voice_readiness_requires_regular_files_and_real_config(
        tmp_path, monkeypatch):
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * 3000)
    monkeypatch.setattr(kokoro, "MIN_KOKORO_MODEL_BYTES", 100)
    monkeypatch.setattr(kokoro, "MIN_KOKORO_VOICES_BYTES", 100)
    monkeypatch.setattr(kokoro, "KOKORO_DIR", tmp_path / "kokoro")
    (tmp_path / "kokoro").mkdir()
    (tmp_path / "kokoro" / "kokoro-v1.0.onnx").symlink_to(big)
    (tmp_path / "kokoro" / "voices-v1.0.bin").write_bytes(b"y" * 3000)
    monkeypatch.setattr(kokoro, "_bundled_child", lambda *a: None)
    assert kokoro.kokoro_ready() is False
    monkeypatch.setattr(piperwake, "MIN_PIPER_VOICE_BYTES", 100)
    monkeypatch.setattr(piperwake, "VOICES_DIR", tmp_path)
    monkeypatch.setattr(piperwake, "_bundled_child", lambda *a: None)
    (tmp_path / piperwake.PIPER_VOICE_FILE).write_bytes(b"z" * 3000)
    (tmp_path / (piperwake.PIPER_VOICE_FILE + ".json")).mkdir()
    assert piperwake.piper_ready() is False
    (tmp_path / (piperwake.PIPER_VOICE_FILE + ".json")).rmdir()
    (tmp_path / (piperwake.PIPER_VOICE_FILE + ".json")).write_text(
        "not json", encoding="utf-8")
    assert piperwake.piper_ready() is False
    (tmp_path / (piperwake.PIPER_VOICE_FILE + ".json")).write_text(
        "{}", encoding="utf-8")
    assert piperwake.piper_ready() is True


def test_whisper_snapshot_symlink_is_not_ready(tmp_path, monkeypatch):
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * 3000)
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "model.bin").symlink_to(big)
    hub = tmp_path / "hub"
    repo = hub / "models--Systran--faster-whisper-small" / "snapshots"
    repo.mkdir(parents=True)
    (repo / "rev").symlink_to(snap, target_is_directory=True)
    monkeypatch.setattr(whisper, "_whisper_hub_dir", lambda: hub)
    monkeypatch.setattr(whisper, "MIN_WHISPER_BYTES", 100)
    assert whisper._hub_whisper_snapshot("small") is None


def test_vision_readiness_requires_gguf_and_complete_granite(
        tmp_path, monkeypatch):
    monkeypatch.setattr(vision, "_candidate_model_dirs", lambda: [tmp_path])
    monkeypatch.setattr(vision, "MIN_QWEN3_MODEL_BYTES", 100)
    monkeypatch.setattr(vision, "MIN_QWEN3_MMPROJ_BYTES", 100)
    big = tmp_path / "big.bin"
    big.write_bytes(b"NOPE" * 1000)
    (tmp_path / vision.QWEN3_VL_MODEL_FILE).symlink_to(big)
    (tmp_path / vision.QWEN3_VL_MMPROJ_FILE).write_bytes(b"NOPE" * 1000)
    assert vision.qwen3_vlm_ready() is False
    (tmp_path / vision.QWEN3_VL_MODEL_FILE).unlink()
    (tmp_path / vision.QWEN3_VL_MODEL_FILE).write_bytes(b"GGUF" * 1000)
    (tmp_path / vision.QWEN3_VL_MMPROJ_FILE).write_bytes(b"GGUF" * 1000)
    assert vision.qwen3_vlm_ready() is True
    granite = tmp_path / vision.GRANITE_DIR_NAME
    for name in vision.GRANITE_ONNX_FILES + vision.GRANITE_META_FILES:
        target = granite / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"")
    assert vision.granite_ready() is False
    for name in vision.GRANITE_ONNX_FILES:
        size = 11000000 if name.endswith("_data") else 10
        with open(granite / name, "wb") as handle:
            handle.truncate(size)
    for name in vision.GRANITE_META_FILES:
        (granite / name).write_text("{}", encoding="utf-8")
    assert vision.granite_ready() is True


def test_overflow_shapes_never_raise():
    assert prog._clean_bytes(10 ** 400) == 0
    assert diag.format_bytes(10 ** 400).endswith("GB")
    assert proxy._human_size(10 ** 400).endswith("GB")
    assert proxy._parse_content_length("9" * 5000) is None
    assert proxy._parse_content_range(
        "bytes 0-" + "9" * 5000 + "/" + "9" * 5000) is None
    prog._save_download_state({"last_failed_at": 10 ** 400})
    assert prog._trim_error("ok\u202eevil\nnext") == "okevil next"
    bad = SimpleNamespace(file_size=-5)
    good = SimpleNamespace(file_size=20000000000)
    assert proxy.zip_bomb_refusal([bad, good], 1000) is not None
    assert proxy._clean_label("brain\u202eevil\nline") == "brainevil line"


def test_download_state_duplicate_and_future_shapes_drop(
        tmp_path, monkeypatch):
    path = tmp_path / "download_state.json"
    monkeypatch.setattr(prog, "_download_state_path", lambda: path)
    monkeypatch.setattr(prog, "_dl_state", None)
    path.write_text(
        '{"last_error": "first", "last_error": "second",'
        ' "last_failed_at": 99999999999}', encoding="utf-8")
    state = prog._download_state()
    assert state["last_error"] is None
    assert state["last_failed_at"] is None
    monkeypatch.setattr(prog, "_dl_state", None)
    path.write_text(json.dumps(
        {"last_error": "real", "last_failed_at": 99999999999}),
        encoding="utf-8")
    state = prog._download_state()
    assert state["last_error"] == "real"
    assert state["last_failed_at"] is None


def test_download_callback_failure_and_junk_dest_never_raise(tmp_path):
    def boom(_line):
        raise RuntimeError("callback died")

    result = proxy.download_file(
        "https://huggingface.co/x.gguf", tmp_path / "x.gguf",
        boom, "brain")
    assert isinstance(result, str)
    result = proxy.download_file(
        "https://huggingface.co/x.gguf", 12345, boom, "brain")
    assert "destination is not usable" in result


def test_download_one_symlink_and_directory_destinations(tmp_path):
    body = b"GGUFdata"
    sha = hashlib.sha256(body).hexdigest()
    target = tmp_path / "target.gguf"
    target.write_bytes(body)
    dest = tmp_path / "model.gguf"
    dest.symlink_to(target)
    with mock.patch.object(
            vlm, "download_file",
            side_effect=lambda url, d, emit, label, cancel: (
                Path(d).write_bytes(body), None)[1]) as download:
        assert vlm._download_one(
            "https://example.com/m.gguf", dest, "vision", sha, 0,
            lambda line: None, None) is None
    assert download.called
    assert not dest.is_symlink()
    folder = tmp_path / "folder.gguf"
    folder.mkdir()
    result = vlm._download_one(
        "https://example.com/m.gguf", folder, "vision", sha, 0,
        lambda line: None, None)
    assert result.startswith("ERROR:")
    assert "not a file" in result


def test_explicit_whisper_model_hidden_and_huge_shapes_refuse(
        monkeypatch):
    for value in ("small\u202eevil", "x" * 300, "small\nnext"):
        monkeypatch.setattr(
            whisper.config_spec, "explicit", lambda key, v=value: v)
        assert whisper.explicit_whisper_model() is None
    monkeypatch.setattr(
        whisper.config_spec, "explicit", lambda key: "small")
    assert whisper.explicit_whisper_model() == "small"


def test_request_vlm_download_junk_kind_echoes_nothing():
    result = vlm.request_vlm_download(kind={"evil": "x" * 5000})
    assert result["started"] is False
    assert "evil" not in result["reason"]
    assert len(result["reason"]) < 100


def test_gui_done_line_never_claims_ready_on_blockers():
    import sys
    import types

    root = Path(__file__).resolve().parent.parent
    pkg = types.ModuleType("voice_assistant")
    pkg.__path__ = [str(root)]
    sys.modules.setdefault("voice_assistant", pkg)
    core_pkg = types.ModuleType("voice_assistant.core")
    core_pkg.__path__ = [str(root / "core")]
    sys.modules.setdefault("voice_assistant.core", core_pkg)
    from gui.window_brain_local import BrainLocalMixin

    emitted = []
    host = SimpleNamespace(
        signals=SimpleNamespace(
            brain_setup_progress=SimpleNamespace(
                emit=lambda line: None),
            brain_setup_completed=SimpleNamespace(
                emit=emitted.append)),
        _set_brain_status=lambda text: None,
        _set_pack_downloading=lambda running: None)
    lines_box = {}

    class FakeDownloads:
        def start(self, progress, done):
            done(lines_box["lines"])
            return True

    with mock.patch(
            "voice_assistant.core.gui_facade.downloads",
            FakeDownloads()):
        for lines in (
                ["Voice (Kokoro) ready.",
                 "NEEDS-BRAIN-CONSENT: download it?"],
                ["ERROR: brain failed", "Voice (Kokoro) ready."],
                ["Brain model download skipped - cloud-only."]):
            lines_box["lines"] = lines
            BrainLocalMixin._setup_local_brain(
                host, record_consent=False)
            assert "Offline pack ready" not in emitted[-1]
        lines_box["lines"] = [
            "Ears (Whisper small) ready.", "Voice (Kokoro) ready.",
            "Brain model ready (Balanced, 2.5 GB)."]
        BrainLocalMixin._setup_local_brain(host, record_consent=False)
        assert "Offline pack ready" in emitted[-1]
