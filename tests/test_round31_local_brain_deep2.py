import os
from pathlib import Path
from unittest import mock

import pytest

from core.voice import local_assets_model as lam
from core.voice import local_assets_proxy as lap


def test_explicit_n_ctx_clamped_both_ways(monkeypatch):
    monkeypatch.setenv("LLM_N_CTX", "512")
    assert lam.effective_n_ctx() == 1024
    monkeypatch.setenv("LLM_N_CTX", "999999999")
    assert lam.effective_n_ctx() == 32768
    monkeypatch.setenv("LLM_N_CTX", "8192")
    assert lam.effective_n_ctx() == 8192
    monkeypatch.setenv("LLM_N_CTX", "banana")
    assert lam.explicit_n_ctx() is None


def test_tier_known_bytes_are_not_exact():
    dest = Path("Qwen3-1.7B-Q4_K_M.gguf")
    assert lap._known_download_bytes(dest) == 1_100_000_000
    assert lap._exact_download_bytes(dest) is None


def test_explicit_model_file_refuses_path_escape(monkeypatch):
    monkeypatch.setenv("LOCAL_MODEL_FILE", "../../evil.gguf")
    assert lam.explicit_model_file() is None
    monkeypatch.setenv("LOCAL_MODEL_FILE", "sub/model.gguf")
    assert lam.explicit_model_file() is None
    monkeypatch.setenv("LOCAL_MODEL_FILE", "my-model.gguf")
    assert lam.explicit_model_file() == "my-model.gguf"


def test_custom_small_model_plausible(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MODEL_FILE", "tiny.gguf")
    path = tmp_path / "tiny.gguf"
    with open(path, "wb") as fh:
        fh.write(b"GGUF")
        fh.truncate(50_000_000)
    assert lam._gguf_plausible(path) is True


def test_tier_file_still_needs_floor(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_MODEL_FILE", raising=False)
    path = tmp_path / "Qwen3-1.7B-Q4_K_M.gguf"
    with open(path, "wb") as fh:
        fh.write(b"GGUF")
        fh.truncate(50_000_000)
    assert lam._gguf_plausible(path) is False


def test_custom_tiny_file_not_plausible(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MODEL_FILE", "tiny.gguf")
    path = tmp_path / "tiny.gguf"
    path.write_bytes(b"GGUF" + b"x" * 100)
    assert lam._gguf_plausible(path) is False


def test_machine_sentence_flattens_gpu():
    profile = {"ram_gb": 16, "cpu_cores": 8,
               "gpu": "RTX\nForged line", "local_tier": "balanced"}
    sentence = lam.machine_profile_sentence(profile)
    assert "\n" not in sentence
    assert "RTX Forged line" in sentence


def test_ram_tier_boundaries():
    assert lam.auto_tier_for_ram(8.59) == "lite"
    assert lam.auto_tier_for_ram(17.2) == "balanced"
    assert lam.auto_tier_for_ram(34.4) == "quality"
    assert lam.auto_tier_for_ram(float("nan")) == "balanced"
    assert lam.auto_tier_for_ram(True) == "balanced"
