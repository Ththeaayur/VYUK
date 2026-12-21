import asyncio
import json
import os
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import pytest

from core.voice import local_assets_model as lam
from core.voice import local_assets_progress as prog
from core.voice import local_assets_proxy as lap
from core.voice import local_assets_vlm as vlm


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


@pytest.mark.parametrize("consented", ["false", "yes", 1, [True]])
def test_vlm_consent_truthiness_never_downloads(consented):
    lines = []
    with mock.patch.object(vlm, "qwen3_vlm_ready", return_value=False), \
            mock.patch.object(vlm, "vlm_tier_allowed",
                              return_value=False), \
            mock.patch.object(vlm, "_download_one") as download:
        vlm._ensure_qwen3_vlm_assets_impl(
            lines.append, consented=consented)
    assert not download.called
    assert any("not downloading" in line for line in lines)


def test_granite_consent_truthiness_never_downloads():
    lines = []
    with mock.patch(
            "core.vision_backend.granite_ready", return_value=False), \
            mock.patch.object(vlm, "vlm_tier_allowed",
                              return_value=False), \
            mock.patch.object(vlm, "_download_one") as download:
        vlm._ensure_granite_assets_impl(lines.append, consented="false")
    assert not download.called


def _consent_status(tmp_path, monkeypatch, text):
    path = tmp_path / "brain_download_consent.json"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(prog, "_brain_consent_path", lambda: path)
    return prog.brain_consent_status()


def test_consent_duplicate_keys_and_undated_accept_refuse(
        tmp_path, monkeypatch):
    today = date.today().isoformat()
    dup = ('{"decision":"declined","decision":"accepted",'
           f'"date":"{today}"}}')
    assert _consent_status(tmp_path, monkeypatch, dup) == "needed"
    assert _consent_status(
        tmp_path, monkeypatch, '{"decision":"accepted"}') == "needed"
    assert _consent_status(
        tmp_path, monkeypatch,
        json.dumps({"decision": "accepted", "date": "banana"})
    ) == "needed"
    assert _consent_status(
        tmp_path, monkeypatch,
        json.dumps({"decision": True, "date": today})) == "needed"


def test_consent_declined_padded_and_future_dates_hold(
        tmp_path, monkeypatch):
    today = date.today()
    padded = json.dumps(
        {"decision": "declined", "date": f" {today.isoformat()} "})
    assert _consent_status(
        tmp_path, monkeypatch, padded) == "declined-today"
    future = json.dumps({
        "decision": "declined",
        "date": (today + timedelta(days=1)).isoformat()})
    assert _consent_status(
        tmp_path, monkeypatch, future) == "declined-today"
    past = json.dumps({
        "decision": "declined",
        "date": (today - timedelta(days=1)).isoformat()})
    assert _consent_status(tmp_path, monkeypatch, past) == "needed"


@pytest.mark.parametrize("url", [
    "http://[::1/x", "https://exa mple.com/x",
    "https://example.com/\x01x", "https://", "https://h:99999/x",
    "ftp://example.com/x", None, 42,
])
def test_download_url_shapes_refuse_without_raising(tmp_path, url):
    result = lap.download_file(
        url, tmp_path / "x.gguf", lambda _line: None, "brain")
    assert result is not None and "not usable" in result


def test_declared_total_far_past_known_size_refuses_before_writing(
        tmp_path):
    dest = tmp_path / "Qwen3-1.7B-Q4_K_M.gguf"
    assert lap._known_download_bytes(dest) == 1_100_000_000
    resp = _Resp(headers={"Content-Length": "2000000000"})
    result = lap._download_once(
        "https://example.com/x.gguf", dest, lambda _line: None,
        "brain", opener=_Opener(resp))
    assert result is not None and "larger than expected" in result
    assert not dest.exists()
    assert not dest.with_suffix(".gguf.part").exists()


def test_vlm_ready_requires_regular_gguf_files(tmp_path, monkeypatch):
    monkeypatch.setattr(vlm, "MIN_VLM_MODEL_BYTES", 10)
    monkeypatch.setattr(vlm, "MIN_VLM_MMPROJ_BYTES", 10)
    model = tmp_path / "model.gguf"
    mmproj = tmp_path / "mmproj.gguf"
    model.write_bytes(b"GGUF" + b"x" * 20)
    mmproj.write_bytes(b"NOPE" + b"x" * 20)
    monkeypatch.setattr(vlm, "vlm_paths", lambda: (model, mmproj))
    assert vlm.vlm_ready() is False
    mmproj.write_bytes(b"GGUF" + b"x" * 20)
    assert vlm.vlm_ready() is True
    link = tmp_path / "link.gguf"
    link.symlink_to(model)
    monkeypatch.setattr(vlm, "vlm_paths", lambda: (link, mmproj))
    assert vlm.vlm_ready() is False


def test_granite_damaged_meta_redownloads_once(tmp_path, monkeypatch):
    monkeypatch.setattr(vlm, "MODELS_DIR", tmp_path)
    base = tmp_path / vlm.GRANITE_DIR_NAME
    base.mkdir(parents=True)
    for rel in vlm.GRANITE_META_FILES:
        (base / rel).write_text("not json", encoding="utf-8")

    def fake_download(_url, dest, _cb, _label, _cancel=None, **_kw):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text('{"ok": true}', encoding="utf-8")
        return None

    lines = []
    with mock.patch(
            "core.vision_backend.granite_ready",
            side_effect=[False, True]), \
            mock.patch.object(vlm, "_download_one", return_value=None), \
            mock.patch.object(vlm, "download_file", fake_download):
        vlm._ensure_granite_assets_impl(lines.append, consented=True)
    assert any("ready" in line for line in lines)
    assert not any(line.startswith("ERROR:") for line in lines)


def test_qwen_download_ok_but_not_ready_is_an_error():
    lines = []
    with mock.patch.object(
            vlm, "qwen3_vlm_ready", return_value=False), \
            mock.patch.object(vlm, "_download_one", return_value=None):
        vlm._ensure_qwen3_vlm_assets_impl(lines.append, consented=True)
    assert any(line.startswith("ERROR:") for line in lines)


def test_machine_profile_tmp_hardlink_never_truncates_target(tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text("secret", encoding="utf-8")
    path = lam.machine_profile_path(tmp_path)
    os.link(outside, path.with_suffix(".tmp"))
    lam.write_machine_profile({"ram_gb": 16}, data_dir=tmp_path)
    assert outside.read_text(encoding="utf-8") == "secret"
    assert lam.read_machine_profile(tmp_path) == {"ram_gb": 16}


@pytest.mark.parametrize("value", ["4_096", "+4096", "4096.0", "٤٠٩٦"])
def test_explicit_n_ctx_ascii_digits_only(monkeypatch, value):
    monkeypatch.setenv("LLM_N_CTX", value)
    assert lam.explicit_n_ctx() is None


def test_custom_model_case_variant_pick_uses_custom_floor(
        tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MODEL_FILE", "Tiny-Custom.GGUF")
    path = tmp_path / "tiny-custom.gguf"
    with open(path, "wb") as handle:
        handle.write(b"GGUF")
        handle.truncate(50_000_000)
    assert lam._gguf_plausible(path) is True


def test_explicit_model_file_bidi_name_refuses(monkeypatch):
    monkeypatch.setenv("LOCAL_MODEL_FILE", "model\u202egufg.gguf")
    assert lam.explicit_model_file() is None


def _fallback_session():
    from core.brain.brain_session_core import BrainSessionCoreMixin, Engine

    session = object.__new__(BrainSessionCoreMixin)
    session._fallback_reason = None
    session._last_status = "ERROR: boom\nForged line"
    session._saw_connected = False
    session._stop_requested = False
    session._stop_gen = 0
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
    return session, statuses, Engine


def test_fallback_build_failure_is_both_failed_not_a_raise():
    session, statuses, engine = _fallback_session()

    def boom():
        raise RuntimeError("no local\nForged")

    session._build_local_inner = boom
    asyncio.run(session._maybe_fallback_to_local(None))
    assert session._engine is engine.GEMINI
    assert "didn't either" in session._fallback_reason
    assert all("\n" not in line for line in statuses)
    assert any("didn't either" in line for line in statuses)


def test_fallback_bind_failure_keeps_cloud_engine():
    session, statuses, engine = _fallback_session()

    class _Inner:
        is_connected = False

        async def start(self, _audio):
            return None

        def stop(self):
            return None

    session._build_local_inner = _Inner

    def bad_bind(_inner):
        raise RuntimeError("does not conform")

    session._bind = bad_bind
    asyncio.run(session._maybe_fallback_to_local(None))
    assert session._engine is engine.GEMINI
    assert any("didn't either" in line for line in statuses)


def test_backoff_nan_and_infinite_shapes_stay_bounded():
    from core.brain.brain_session_core import BrainSessionCoreMixin

    session = object.__new__(BrainSessionCoreMixin)
    session._cloud_backoff_until = {}
    session._engine = None
    session._backoff_random = lambda _a, _b: float("nan")
    session._backoff_clock = lambda: 1000.0
    delay = session.record_cloud_backoff(provider="gemini")
    assert 60.0 <= delay <= 300.0
    assert session.cloud_backoff_remaining(
        provider="gemini", now=1000.0) == delay
    session._backoff_random = lambda _a, _b: 100.0
    session.record_cloud_backoff(provider="gemini", now=float("inf"))
    remaining = session.cloud_backoff_remaining(
        provider="gemini", now=1000.0)
    assert 0.0 <= remaining <= 300.0
    session.record_cloud_backoff(provider="gemini", now="soon")
    session._cloud_backoff_until["gemini"] = float("inf")
    assert session.cloud_backoff_remaining(
        provider="gemini", now=1000.0) == 0.0
