import asyncio
import os
from pathlib import Path
from unittest import mock

import pytest

from core.voice import local_assets_model as lam
from core.voice import local_assets_proxy as lap


class _Resp:
    def __init__(self, body=b"GGUFdata", status=200, headers=None):
        self.body = body
        self.status = status
        self.headers = headers or {}
        self.done = False

    def read(self, _n=-1):
        if self.done:
            return b""
        self.done = True
        return self.body

    def geturl(self):
        return "https://example.com/x.gguf"

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _Opener:
    def __init__(self, resp):
        self.resp = resp

    def open(self, _req, timeout=None):
        return self.resp


def _download(tmp_path, resp, name="custom.gguf"):
    dest = tmp_path / name
    result = lap._download_once(
        "https://example.com/x.gguf", dest, lambda _line: None,
        "brain", opener=_Opener(resp))
    return dest, result


def test_part_symlink_is_never_followed_or_promoted(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    dest = tmp_path / "custom.gguf"
    dest.with_suffix(".gguf.part").symlink_to(outside)
    result = lap._download_once(
        "https://example.com/x.gguf", dest, lambda _line: None,
        "brain", opener=_Opener(_Resp()))
    assert result is not None and "not a regular file" in result
    assert outside.read_text() == "secret"
    assert not dest.exists()


@pytest.mark.parametrize("resp", [
    _Resp(status=404),
    _Resp(status="200"),
    _Resp(headers={"Content-Length": "-5"}),
    _Resp(headers={"Content-Length": "banana"}),
    _Resp(body=b"data", status=206, headers={
        "Content-Length": "4",
        "Content-Range": "bytes 4-7/999"}),
    _Resp(body=b"data", status=206, headers={
        "Content-Length": "4",
        "Content-Range": "bytes 4-999/8"}),
    _Resp(body=b"data", status=206, headers={
        "Content-Length": "4",
        "Content-Range": "bytes 0-3/*"}),
])
def test_download_status_length_and_range_shapes_refuse(tmp_path, resp):
    dest, result = _download(tmp_path, resp)
    assert result is not None
    assert not dest.exists()


def test_download_overshoot_is_removed_not_kept_for_resume(tmp_path):
    dest, result = _download(
        tmp_path, _Resp(body=b"GGUFdata-more",
                        headers={"Content-Length": "4"}))
    assert result is not None and "larger than expected" in result
    assert not dest.exists()
    assert not dest.with_suffix(".gguf.part").exists()


def test_tier_pin_matches_case_variant_filename():
    dest = Path("qwen3-1.7b-q4_k_m.gguf")
    assert lap._tier_sha256(dest) is not None
    assert lap._known_download_bytes(dest) == 1_100_000_000
    assert lam.model_tier_for(dest.name)[0] == "lite"


@pytest.mark.parametrize("value", [
    "sub\\evil.gguf", "C:evil.gguf", "model.gguf:ads",
    "CON.gguf", "model.gguf.", ".gguf", "a" * 300 + ".gguf",
])
def test_explicit_model_file_windows_shapes_refuse(monkeypatch, value):
    monkeypatch.setenv("LOCAL_MODEL_FILE", value)
    assert lam.explicit_model_file() is None


def test_partial_balanced_tier_is_not_ready(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_MODEL_FILE", raising=False)
    path = tmp_path / "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
    with open(path, "wb") as handle:
        handle.write(b"GGUF")
        handle.truncate(1_500_000_000)
    assert lam._gguf_plausible(path) is False
    with open(path, "r+b") as handle:
        handle.truncate(2_100_000_000)
    assert lam._gguf_plausible(path) is True


def test_model_symlink_and_directory_are_not_ready(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_MODEL_FILE", raising=False)
    target = tmp_path / "target.gguf"
    with open(target, "wb") as handle:
        handle.write(b"GGUF")
        handle.truncate(50_000_000)
    monkeypatch.setenv("LOCAL_MODEL_FILE", "tiny.gguf")
    link = tmp_path / "tiny.gguf"
    link.symlink_to(target)
    assert lam._gguf_plausible(link) is False
    assert lam._gguf_plausible(tmp_path) is False


def test_machine_profile_sentence_shapes_do_not_crash_or_forge():
    sentence = lam.machine_profile_sentence({
        "ram_gb": 1e100, "cpu_cores": 10 ** 30,
        "gpu": "RTX\nForged", "local_tier": ["lite"]})
    assert "RAM unknown" in sentence
    assert "cores unknown" in sentence
    assert "Balanced brain" in sentence
    assert "\n" not in sentence
    assert len(sentence) < 200


def test_machine_profile_read_and_write_bounds(tmp_path):
    path = lam.machine_profile_path(tmp_path)
    path.write_text("x" * 70000, encoding="utf-8")
    assert lam.read_machine_profile(tmp_path) is None
    with pytest.raises(ValueError):
        lam.write_machine_profile({"gpu": "x" * 70000},
                                  data_dir=tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("secret", encoding="utf-8")
    tmp = path.with_suffix(".tmp")
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    tmp.symlink_to(outside)
    lam.write_machine_profile({"ram_gb": 16}, data_dir=tmp_path)
    assert outside.read_text(encoding="utf-8") == "secret"
    assert lam.read_machine_profile(tmp_path) == {"ram_gb": 16}


def test_download_url_scheme_and_label_shapes(tmp_path):
    lines = []
    result = lap.download_file(
        "file:///etc/passwd", tmp_path / "x.gguf", lines.append,
        "brain\nForged")
    assert result is not None and "not usable" in result
    assert "\n" not in result


def test_context_message_cap_scales_with_small_window():
    source = Path(
        "core/voice/local_client_builtin.py").read_text(
            encoding="utf-8")
    assert "max(2000, int(total_budget" not in source
    assert "while window and _assembled_tokens()" in source


def test_fallback_silent_local_failure_is_both_failed():
    from core.brain.brain_session_core import BrainSessionCoreMixin

    session = object.__new__(BrainSessionCoreMixin)
    session._fallback_reason = "cloud reason"
    session._last_status = None
    session._saw_connected = False
    session._stop_requested = False
    session._stop_gen = 0
    from core.brain.brain_session_core import Engine

    session._engine = Engine.GEMINI
    session._inner = mock.Mock(is_connected=False)
    session._quota_fallback_done = False
    session._quota_exhausted = False
    session._auth_fallback_done = False
    session._auth_failed = False
    session._offline_probe = None
    statuses = []
    session._emit_status = statuses.append
    session._stop_gen_now = lambda: 0
    session._bind = lambda inner: setattr(session, "_inner", inner)

    class _Inner:
        is_connected = "false"

        async def start(self, _audio):
            return None

        def stop(self):
            return None

    session._build_local_inner = _Inner
    asyncio.run(session._maybe_fallback_to_local(None))
    assert "didn't either" in session._fallback_reason
    assert any("didn't either" in line for line in statuses)
