"""Local vision backend adapter (B5, 2026-11-06).

ONE adapter, two model configs, no new inference engine:

- Qwen3-VL-2B (screen understanding) runs through the EXISTING
  llama.cpp VLM machinery — the same Llama + mtmd chat-handler
  shape core/voice/local_client_vlm.py already drives for the
  Qwen2.5-VL-3B pair. Only the pair config is new.
- Granite-Docling-258M (document reading) runs through the
  EXISTING onnxruntime dependency (already used by VAD, SmartTurn
  and the embeddings toolbox) plus transformers' AutoProcessor —
  the model publisher's own reference flow from the ONNX card,
  ported to local paths. No new engine is implemented here.

Weights are NEVER downloaded by this module and NEVER bundled:
a call resolves the pair from disk (bundled install copy, then
data/models, then the VYUK_VISION_MODELS_DIR override) or says
so honestly. The provisioner (ensure_vlm_assets, core/voice/
local_assets_vlm.py) flipped to the Qwen3-VL-2B pair in Phase
17.1 (R-17.1, option A): consented first-use download,
resumable, pausable, SHA-256-verified; Granite-Docling-258M
arrives through the same mechanism (ensure_granite_assets).
The Qwen2.5-VL pair stays as the legacy fallback only.

Licence re-read (B5, 2026-11-06 — the owed L4 frontmatter
re-read, recorded in core/pilot_licences_senses.py):
- Qwen3-VL: Apache-2.0. Official Qwen/Qwen3-VL-2B-Instruct card
  opened; Ollama's library license blob for qwen3-vl carries the
  full Apache License 2.0 text; Furiosa docs: "released under the
  Apache 2.0 License"; derivative cards: "Base Model License: The
  original Qwen3-VL model is licensed under Apache 2.0 by Alibaba
  Cloud". Commercial use allowed under Apache 2.0 (include the
  license + copyright notice). Note: Qwen's older research licence
  with MAU terms applies to OTHER Qwen models, not Qwen3-VL.
- Granite-Docling-258M: Apache-2.0. onnx-community card
  frontmatter "license: apache-2.0" (base_model
  ibm-granite/granite-docling-258M); IBM announcement: "available
  on Hugging Face through a standard Apache 2.0 license"; IBM
  Granite docs: "released under the Apache 2.0 license, ensuring
  it is freely available for both research and commercial use".

Every call returns a dict with ok/engine/model/reason and
elapsed_s (total) + inference_s (model time) — the timing the
field leg needs to answer whether the model feels fast on his
laptop. A call never fabricates a vision result: weights missing,
a missing handler, a missing optional runtime, or a load failure
all return ok False naming the cause.
"""

from __future__ import annotations

import os
from . import config_spec
import threading
import time
from pathlib import Path

# INTENTIONAL: cross-module import — asset facts live in
# local_assets_model, the same source vlm_paths() reads.
from .voice.local_assets_model import MODELS_DIR, _bundled_child, _regular_size, _size

# ---------------------------------------------------------------------------
# Model configs
# ---------------------------------------------------------------------------

# Qwen3-VL-2B GGUF pair. Repo verified (Jetson Orin guide table +
# unsloth/lmstudio-community listings): ggml-org ships the
# Qwen3-VL-2B-Instruct-GGUF repo. The mmproj filename below is
# verified (yzma USAGE.md example list). The model filename is the
# ggml-org naming convention shared with the Qwen2.5-VL pair — the
# resolution below SCANS for *Qwen3-VL-2B-Instruct*.gguf rather
# than trusting the preferred name, so any quant variant resolves.
QWEN3_VL_REPO = "ggml-org/Qwen3-VL-2B-Instruct-GGUF"
QWEN3_VL_MODEL_FILE = "Qwen3-VL-2B-Instruct-Q4_K_M.gguf"
QWEN3_VL_MMPROJ_FILE = "mmproj-Qwen3-VL-2B-Instruct-Q8_0.gguf"

# Conservative UNMEASURED floors (not publisher-measured pins like
# the Qwen2.5-VL pair's): a real 2B quant file is ~1.1 GB+, a real
# mmproj ~300 MB+, so anything below these is a placeholder or a
# truncation. The load itself is the real check; the floors only
# keep a stub file from counting as ready. Field-measured pins
# replace these once real weights land.
MIN_QWEN3_MODEL_BYTES = 1_000_000_000
MIN_QWEN3_MMPROJ_BYTES = 200_000_000

# Granite-Docling-258M ONNX asset (onnx-community repo, per the
# card's own usage snippet: three sessions + processor + config).
GRANITE_REPO = "onnx-community/granite-docling-258M-ONNX"
GRANITE_DIR_NAME = "granite-docling-258M-ONNX"
GRANITE_ONNX_FILES = (
    "onnx/vision_encoder.onnx",
    "onnx/vision_encoder.onnx_data",
    "onnx/embed_tokens.onnx",
    "onnx/embed_tokens.onnx_data",
    "onnx/decoder_model_merged.onnx",
    "onnx/decoder_model_merged.onnx_data",
)
GRANITE_META_FILES = ("config.json", "preprocessor_config.json")
GRANITE_PROMPT = "Convert this page to docling."

_DEFAULT_DESCRIBE_PROMPT = (
    "Describe this screenshot in plain words for someone who "
    "cannot see it: what app or page it shows, what is on it, "
    "any visible text that matters, and anything that looks like "
    "an error, a prompt waiting for an answer, or a notable "
    "change. Be specific and factual; do not invent details."
)
# Mirrors core/voice/local_client_vlm._VLM_DESCRIBE_PROMPT (kept
# as a copy so this module never imports the frame path — the
# frame path imports this module, not the reverse).

# Phase 17.1 (D2) — per-content-kind prompts. The model is the
# same; the QUESTION is what makes it see a chart as a chart.
# A generic prompt returns generic prose; a chart prompt returns
# a trend. The kind is chosen by the caller (question wording +
# cheap hints, see classify_kind), never guessed silently, and
# the answer always names the kind it assumed so a wrong kind is
# correctable by voice ("no, it's a photo").
KIND_PROMPTS = {
    "chart": (
        "This image is a chart or graph. Read it as a chart: name "
        "the chart type, the axes and their labels, each data series, "
        "the overall trend (rising, falling, flat, peaked), the key "
        "values with their labels, and what changed most. Quote every "
        "number exactly as shown. If a value is unreadable, say which "
        "one — do not guess it."),
    "diagram": (
        "This image is a diagram. Read it as a diagram: name the "
        "nodes or boxes, how they connect, the direction of flow, "
        "and what leads to what. Quote every label exactly as shown. "
        "If a connection is unclear, say so — do not invent one."),
    "photo": (
        "This is a photograph. Describe what it shows: the subject, "
        "the setting, the notable content, and any visible text "
        "quoted exactly. Say plainly if something cannot be told "
        "from the photo — do not invent detail."),
    "handwriting": (
        "This is handwriting. Transcribe it word for word. Mark "
        "every word you are unsure about like this: [unclear: "
        "word?] — never smooth over illegibility into a confident "
        "guess. If a word cannot be read at all, write [illegible] "
        "for it. Do not correct spelling or grammar."),
    "document": (
        "This is a document page. Read it as a document: its "
        "structure (headings, sections), the key facts, and any "
        "numbers or dates quoted exactly. If a line is unreadable, "
        "say which one — do not guess it."),
    "generic": _DEFAULT_DESCRIBE_PROMPT,
}

#: The content kinds classify_kind can return. "unknown" means
#: no kind could be chosen from the question + hints — the
#: generic prompt runs and the answer says so.
KINDS = ("chart", "diagram", "photo", "handwriting", "document",
         "generic", "unknown")

# Cheap kind signals from the question's wording. Each kind's
# words are matched on word boundaries in the lowercased
# question; the first kind with a hit wins, in KIND_WORDS
# order. A question naming no kind is "unknown" — never a
# silent guess.
_KIND_WORDS = (
    ("chart", ("chart", "graph", "trend", "axis", "axes", "bar",
               "line chart", "pie", "histogram", "plot")),
    ("diagram", ("diagram", "flowchart", "flow chart", "architecture",
                 "wiring", "schematic", "org chart")),
    ("handwriting", ("handwriting", "handwritten", "hand written",
                     "note", "my writing")),
    ("document", ("document", "page", "scan", "scanned", "pdf",
                  "letter", "form")),
    ("photo", ("photo", "photograph", "picture", "image", "in this",
               "look like", "show")),
)

_QWEN_DESCRIBE_MAX_TOKENS = 320
_GRANITE_MAX_NEW_TOKENS = 4096  # the card's own cap


# ---------------------------------------------------------------------------
# Resolution — disk only, never a download
# ---------------------------------------------------------------------------

def _gguf_ready(path: Path, floor: int) -> bool:
    if _regular_size(path) <= floor:
        return False
    try:
        with open(path, "rb") as handle:
            return handle.read(4) == b"GGUF"
    except OSError:
        return False


def _candidate_model_dirs() -> list[Path]:
    """Where vision weights may live, in priority order: the
    explicit override, then the bundled install copy, then
    data/models."""
    dirs: list[Path] = []
    override = config_spec.env("VYUK_VISION_MODELS_DIR").strip()
    if override:
        dirs.append(Path(override))
    bundled = _bundled_child("models")
    if bundled is not None:
        dirs.append(bundled)
    dirs.append(MODELS_DIR)
    return dirs


def _scan_pair(model_glob: str, mmproj_glob: str,
               model_floor: int, mmproj_floor: int,
               preferred_model: str, preferred_mmproj: str,
               ) -> tuple[Path | None, Path | None, list[str]]:
    """Resolve a (model, mmproj) GGUF pair by scan across the
    candidate dirs. Returns (model, mmproj, missing): a path is
    None when no candidate clears its floor. A preferred filename
    wins when present; several non-preferred candidates is an
    ambiguity the caller reports, not a guess."""
    missing: list[str] = []
    model: Path | None = None
    mmproj: Path | None = None
    for directory in _candidate_model_dirs():
        if not directory.is_dir():
            continue
        if model is None:
            preferred = directory / preferred_model
            if _gguf_ready(preferred, model_floor):
                model = preferred
            else:
                cands = sorted(
                    p for p in directory.glob(model_glob)
                    if not p.name.startswith("mmproj")
                    and _gguf_ready(p, model_floor))
                if len(cands) == 1:
                    model = cands[0]
                elif len(cands) > 1:
                    missing.append(
                        "ambiguous model files: "
                        + ", ".join(p.name for p in cands))
        if mmproj is None:
            preferred_p = directory / preferred_mmproj
            if _gguf_ready(preferred_p, mmproj_floor):
                mmproj = preferred_p
            else:
                cands = sorted(
                    p for p in directory.glob(mmproj_glob)
                    if _gguf_ready(p, mmproj_floor))
                if len(cands) == 1:
                    mmproj = cands[0]
                elif len(cands) > 1:
                    missing.append(
                        "ambiguous mmproj files: "
                        + ", ".join(p.name for p in cands))
        if model is not None and mmproj is not None:
            break
    if model is None and not any("model files" in m for m in missing):
        missing.append("model file (*Qwen3-VL-2B-Instruct*.gguf)")
    if mmproj is None and not any("mmproj files" in m for m in missing):
        missing.append("mmproj file (mmproj-Qwen3-VL-2B-Instruct*.gguf)")
    return model, mmproj, missing


def qwen3_vlm_paths() -> tuple[Path | None, Path | None, list[str]]:
    """The resolved Qwen3-VL-2B pair, or (None, None, missing)."""
    return _scan_pair(
        "*Qwen3-VL-2B-Instruct*.gguf",
        "mmproj-Qwen3-VL-2B-Instruct*.gguf",
        MIN_QWEN3_MODEL_BYTES, MIN_QWEN3_MMPROJ_BYTES,
        QWEN3_VL_MODEL_FILE, QWEN3_VL_MMPROJ_FILE)


def qwen3_vlm_ready() -> bool:
    """True when both halves of the Qwen3-VL-2B pair are on disk
    and clear their floors."""
    model, mmproj, _ = qwen3_vlm_paths()
    return model is not None and mmproj is not None


def granite_dir() -> tuple[Path | None, list[str]]:
    """The resolved Granite-Docling ONNX snapshot dir, or
    (None, missing-files). The snapshot mirrors the repo layout:
    the six onnx/ files plus config.json and
    preprocessor_config.json at its root."""
    incomplete = None
    for directory in _candidate_model_dirs():
        candidate = directory / GRANITE_DIR_NAME
        if not candidate.is_dir() or candidate.is_symlink():
            continue
        missing = []
        for name in GRANITE_ONNX_FILES:
            floor = 10000000 if name.endswith("_data") else 0
            if _regular_size(candidate / name) <= floor:
                missing.append(name)
        for name in GRANITE_META_FILES:
            meta = candidate / name
            if not 0 < _regular_size(meta) <= 1048576:
                missing.append(name)
                continue
            try:
                import json

                if not isinstance(
                        json.loads(meta.read_text(encoding="utf-8")),
                        dict):
                    missing.append(name)
            except Exception:
                missing.append(name)
        if not missing:
            return candidate, []
        if incomplete is None:
            incomplete = (candidate, missing)
    if incomplete is not None:
        return incomplete
    return None, list(GRANITE_ONNX_FILES + GRANITE_META_FILES)


def granite_ready() -> bool:
    """True when the Granite-Docling ONNX snapshot is complete."""
    directory, missing = granite_dir()
    return directory is not None and not missing


def vision_status() -> dict:
    """One read-only snapshot for the doctor / Settings. Pure
    reads; never raises."""
    qwen_model, qwen_mmproj, qwen_missing = qwen3_vlm_paths()
    granite_path, granite_missing = granite_dir()
    return {
        "qwen3-vl-2b": {
            "ready": qwen_model is not None and qwen_mmproj is not None,
            "repo": QWEN3_VL_REPO,
            "model_file": qwen_model.name if qwen_model else None,
            "mmproj_file": qwen_mmproj.name if qwen_mmproj else None,
            "missing": qwen_missing,
        },
        "granite-docling-258m": {
            "ready": granite_path is not None and not granite_missing,
            "repo": GRANITE_REPO,
            "dir": str(granite_path) if granite_path else None,
            "missing": granite_missing,
        },
    }


# ---------------------------------------------------------------------------
# Qwen3-VL leg — the existing llama.cpp VLM machinery
# ---------------------------------------------------------------------------

_llama_cache: dict[str, object] = {}
_llama_failed: set[str] = set()
_llama_lock = threading.Lock()


def _qwen3_handler_class():
    """The Qwen3-VL mtmd chat handler of the installed
    llama-cpp-python build, or None when the build lacks it
    (older wheel, non-mtmd build). Confirmed to exist in
    vision-capable wheels (Qwen3VLChatHandler)."""
    try:
        from llama_cpp.llama_chat_format import Qwen3VLChatHandler

        return Qwen3VLChatHandler
    except Exception:  # noqa: BLE001 — any import surprise = unavailable
        return None


def qwen3_handler_available() -> bool:
    """True when the installed llama_cpp build exposes the
    Qwen3-VL chat handler."""
    return _qwen3_handler_class() is not None


def _load_qwen3_llama():
    """Loads (and caches) the Qwen3-VL Llama with its mtmd chat
    handler — the _ensure_vlm_llama pattern (GPU first, one CPU
    retry, then a latched failure). Raises on failure; the
    caller converts it into the honest load-failed record."""
    key = "qwen3-vl-2b"
    if key in _llama_cache:
        return _llama_cache[key]
    if key in _llama_failed:
        raise RuntimeError("Qwen3-VL load already failed this run")
    with _llama_lock:
        if key in _llama_cache:
            return _llama_cache[key]
        model_path, mmproj_path, _ = qwen3_vlm_paths()
        handler_cls = _qwen3_handler_class()
        if handler_cls is None:
            raise RuntimeError(
                "no Qwen3VLChatHandler in the installed llama_cpp "
                "build")
        from llama_cpp import Llama

        last_exc: Exception | None = None
        for n_gpu_layers in (-1, 0):
            try:
                handler = handler_cls(
                    clip_model_path=str(mmproj_path), verbose=False)
                llama = Llama(
                    model_path=str(model_path),
                    chat_handler=handler,
                    n_ctx=4096,
                    n_gpu_layers=n_gpu_layers,
                    verbose=False,
                )
                _llama_cache[key] = llama
                return llama
            except Exception as exc:  # noqa: BLE001 — one CPU retry
                last_exc = exc
        _llama_failed.add(key)
        raise RuntimeError(
            f"Qwen3-VL load failed: {last_exc}") from last_exc


def describe(image_bytes: bytes, prompt: str = "",
             model: str = "qwen3-vl-2b",
             max_tokens: int = _QWEN_DESCRIBE_MAX_TOKENS) -> dict:
    """Describe an image with the local Qwen3-VL model.

    Returns ok True with {text, elapsed_s, inference_s} on a
    model-produced description, else ok False with a reason
    (unknown-model / model-not-wired / empty-image /
    weights-missing / handler-unavailable / load-failed /
    empty-reply) naming what is missing. Never a fabricated
    description."""
    t0 = time.monotonic()
    base = {"engine": "qwen3-vl", "model": model}

    def _fail(reason: str, detail: str) -> dict:
        return {**base, "ok": False, "reason": reason, "detail": detail,
                "elapsed_s": round(time.monotonic() - t0, 3)}

    if model not in ("qwen3-vl-2b", "qwen3-vl-4b"):
        return _fail("unknown-model",
                     f"No Qwen3-VL model named {model!r} exists.")
    if model != "qwen3-vl-2b":
        return _fail(
            "model-not-wired",
            "Only the Qwen3-VL-2B pair is wired in this batch; "
            "the 4B pair has no backend yet.")
    if not image_bytes:
        return _fail("empty-image", "No image bytes were supplied.")
    model_path, mmproj_path, missing = qwen3_vlm_paths()
    if model_path is None or mmproj_path is None:
        return _fail(
            "weights-missing",
            "The Qwen3-VL-2B GGUF pair is not on disk "
            f"({'; '.join(missing)}). Place the pair from "
            f"{QWEN3_VL_REPO} under data/models (or set "
            "VYUK_VISION_MODELS_DIR); nothing is downloaded "
            "silently.")
    if not qwen3_handler_available():
        return _fail(
            "handler-unavailable",
            "The installed llama_cpp build has no "
            "Qwen3VLChatHandler — the vision wheel is missing or "
            "too old.")
    try:
        llama = _load_qwen3_llama()
    except Exception as exc:  # noqa: BLE001 — load failure is a record
        return _fail("load-failed", str(exc))
    import base64

    data_uri = ("data:image/jpeg;base64,"
                + base64.b64encode(image_bytes).decode("ascii"))
    text_prompt = (prompt or "").strip() or _DEFAULT_DESCRIBE_PROMPT
    t_inf = time.monotonic()
    try:
        reply = llama.create_chat_completion(
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image_url",
                     "image_url": {"url": data_uri}},
                    {"type": "text", "text": text_prompt},
                ],
            }],
            max_tokens=max_tokens,
            temperature=0.2,
        )
    except Exception as exc:  # noqa: BLE001 — inference failure is a record
        return _fail("load-failed", f"inference failed: {exc}")
    inference_s = round(time.monotonic() - t_inf, 3)
    choices = (reply or {}).get("choices") or []
    message = (choices[0].get("message") if choices else {}) or {}
    text = (message.get("content") or "").strip()
    if not text:
        return {**base, "ok": False, "reason": "empty-reply",
                "detail": "The model returned no description.",
                "elapsed_s": round(time.monotonic() - t0, 3),
                "inference_s": inference_s}
    return {**base, "ok": True, "text": text,
            "elapsed_s": round(time.monotonic() - t0, 3),
            "inference_s": inference_s,
            "handler": "Qwen3VLChatHandler"}


# ---------------------------------------------------------------------------
# Granite-Docling leg — the ONNX card's own reference flow
# ---------------------------------------------------------------------------

_granite_cache: dict | None = None
_granite_failed = False
_granite_lock = threading.Lock()


def _load_granite() -> dict:
    """Loads (and caches) the Granite-Docling ONNX runtime: the
    processor + config via transformers, and the three
    onnxruntime sessions from the card's usage snippet. Raises on
    failure; the caller converts it into the honest record."""
    global _granite_cache, _granite_failed
    if _granite_cache is not None:
        return _granite_cache
    if _granite_failed:
        raise RuntimeError("Granite-Docling load already failed this run")
    with _granite_lock:
        if _granite_cache is not None:
            return _granite_cache
        directory, missing = granite_dir()
        if directory is None or missing:
            raise RuntimeError(
                "Granite-Docling weights missing: "
                + "; ".join(missing))
        try:
            from transformers import AutoConfig, AutoProcessor
        except ImportError as exc:
            raise RuntimeError(
                "transformers is not installed in this build, so "
                "the Granite-Docling processor cannot run") from exc
        try:
            import onnxruntime as ort
        except ImportError as exc:
            raise RuntimeError(
                "onnxruntime is not installed in this build, so "
                "the Granite-Docling sessions cannot run") from exc
        try:
            config = AutoConfig.from_pretrained(str(directory))
            processor = AutoProcessor.from_pretrained(str(directory))
            onnx_dir = directory / "onnx"
            sessions = {
                "vision": ort.InferenceSession(
                    str(onnx_dir / "vision_encoder.onnx")),
                "embed": ort.InferenceSession(
                    str(onnx_dir / "embed_tokens.onnx")),
                "decoder": ort.InferenceSession(
                    str(onnx_dir / "decoder_model_merged.onnx")),
            }
        except Exception as exc:  # noqa: BLE001 — load failure is a record
            _granite_failed = True
            raise RuntimeError(
                f"Granite-Docling load failed: {exc}") from exc
        _granite_cache = {
            "config": config, "processor": processor,
            "sessions": sessions, "dir": directory,
        }
        return _granite_cache


def read_page(image_bytes: bytes, bbox: tuple | None = None,
              max_new_tokens: int = _GRANITE_MAX_NEW_TOKENS) -> dict:
    """Read a page (or one bbox region) to structured DocTags
    text with the local Granite-Docling-258M model — the ONNX
    card's three-session generation loop, ported to local paths.

    Returns ok True with {text, doctags, mode, elapsed_s,
    inference_s} on a model-produced read, else ok False with a
    reason (empty-image / bad-bbox / weights-missing /
    transformers-absent / onnxruntime-absent / load-failed /
    empty-reply) naming what is missing. Never a fabricated
    transcription."""
    t0 = time.monotonic()
    base = {"engine": "granite-docling-258m",
            "mode": "region" if bbox is not None else "full-page",
            "bbox": list(bbox) if bbox is not None else None}

    def _fail(reason: str, detail: str) -> dict:
        return {**base, "ok": False, "reason": reason, "detail": detail,
                "elapsed_s": round(time.monotonic() - t0, 3)}

    if not image_bytes:
        return _fail("empty-image", "No image bytes were supplied.")
    directory, missing = granite_dir()
    if directory is None or missing:
        return _fail(
            "weights-missing",
            "The Granite-Docling ONNX snapshot is not on disk "
            f"({'; '.join(missing)}). Place the "
            f"{GRANITE_DIR_NAME} snapshot from {GRANITE_REPO} "
            "under data/models (or set VYUK_VISION_MODELS_DIR); "
            "nothing is downloaded silently.")
    try:
        from PIL import Image
    except ImportError as exc:
        return _fail("load-failed",
                     f"PIL is not installed in this build: {exc}")
    import io

    try:
        image = Image.open(io.BytesIO(image_bytes))
        image.load()
    except Exception as exc:  # noqa: BLE001 — undecodable bytes
        return _fail("bad-image", f"Image bytes could not be decoded: {exc}")
    if bbox is not None:
        try:
            x, y, w, h = (int(v) for v in bbox)
            if w <= 0 or h <= 0:
                raise ValueError("non-positive region size")
            image = image.crop((x, y, x + w, y + h))
        except Exception as exc:  # noqa: BLE001 — bad bbox is a record
            return _fail("bad-bbox", f"bbox {bbox!r} is unusable: {exc}")
    try:
        runtime = _load_granite()
    except Exception as exc:  # noqa: BLE001 — load failure is a record
        detail = str(exc)
        if "transformers is not installed" in detail:
            return _fail("transformers-absent", detail)
        if "onnxruntime is not installed" in detail:
            return _fail("onnxruntime-absent", detail)
        return _fail("load-failed", detail)
    import numpy as np

    config = runtime["config"]
    processor = runtime["processor"]
    sessions = runtime["sessions"]
    text_config = config.text_config
    num_key_value_heads = text_config.num_key_value_heads
    head_dim = text_config.head_dim
    num_hidden_layers = text_config.num_hidden_layers
    eos_token_id = text_config.eos_token_id
    image_token_id = config.image_token_id
    messages = [{
        "role": "user",
        "content": [
            {"type": "image"},
            {"type": "text", "text": GRANITE_PROMPT},
        ],
    }]
    t_inf = time.monotonic()
    try:
        prompt = processor.apply_chat_template(
            messages, add_generation_prompt=True)
        inputs = processor(text=prompt, images=[image],
                           return_tensors="np")
        batch_size = inputs["input_ids"].shape[0]
        past_key_values = {
            f"past_key_values.{layer}.{kv}": np.zeros(
                [batch_size, num_key_value_heads, 0, head_dim],
                dtype=np.float32)
            for layer in range(num_hidden_layers)
            for kv in ("key", "value")
        }
        image_features = None
        input_ids = inputs["input_ids"]
        attention_mask = inputs["attention_mask"]
        generated_tokens = np.array([[]], dtype=np.int64)
        for _ in range(max_new_tokens):
            inputs_embeds = sessions["embed"].run(
                None, {"input_ids": input_ids})[0]
            if image_features is None:
                image_features = sessions["vision"].run(None, dict(
                    pixel_values=inputs["pixel_values"],
                    pixel_attention_mask=inputs[
                        "pixel_attention_mask"].astype(np.bool_),
                ))[0]
                inputs_embeds[
                    inputs["input_ids"] == image_token_id
                ] = image_features.reshape(
                    -1, image_features.shape[-1])
            logits, *present_key_values = sessions["decoder"].run(
                None, dict(
                    inputs_embeds=inputs_embeds,
                    attention_mask=attention_mask,
                    **past_key_values,
                ))
            input_ids = logits[:, -1].argmax(-1, keepdims=True)
            attention_mask = np.concatenate(
                [attention_mask, np.ones((batch_size, 1), dtype=np.int64)],
                axis=-1)
            for j, key in enumerate(past_key_values):
                past_key_values[key] = present_key_values[j]
            generated_tokens = np.concatenate(
                [generated_tokens, input_ids], axis=-1)
            if (input_ids == eos_token_id).all():
                break
        text = processor.batch_decode(
            generated_tokens, skip_special_tokens=False)[0]
    except Exception as exc:  # noqa: BLE001 — inference failure is a record
        return _fail("load-failed", f"inference failed: {exc}")
    inference_s = round(time.monotonic() - t_inf, 3)
    text = (text or "").strip()
    if not text:
        return {**base, "ok": False, "reason": "empty-reply",
                "detail": "The model returned no text.",
                "elapsed_s": round(time.monotonic() - t0, 3),
                "inference_s": inference_s}
    return {**base, "ok": True, "text": text, "doctags": text,
            "elapsed_s": round(time.monotonic() - t0, 3),
            "inference_s": inference_s}


# ---------------------------------------------------------------------------
# Phase 17.1 — the shared visual-understanding layer (D1–D6)
#
# One seam for screen bytes and file bytes: describe_image()
# runs the understanding ladder (guard is the CALLER's job —
# the capture path runs foreground_capture_block before any
# pixels exist, and the seam re-checks supplied OCR text with
# capture_guard.check_text when it is given). Phases 19.11 and
# 20.3 describe through this seam; no second describe path
# exists. The VLM never enters a loop: one describe call is a
# one-shot per question, never a per-frame / per-scroll reader.
# ---------------------------------------------------------------------------

import re as _re


def classify_kind(question: str = "", ocr_text: str = "",
                  control_names=None) -> str:
    """The content kind for a describe question, from the
    question's wording first, then cheap hints. Returns one of
    KINDS; "unknown" when nothing names a kind — never a silent
    guess. Pure; never raises."""
    try:
        q = " ".join(str(question or "").split()).lower()
        for kind, words in _KIND_WORDS:
            for word in words:
                if word in q:
                    return kind
        # Cheap hints from the evidence (no model call): dense
        # numbers + few controls reads like a chart or a table
        # of figures; almost no OCR text + no controls reads
        # like a photo.
        ocr = str(ocr_text or "")
        digits = sum(ch.isdigit() for ch in ocr)
        controls = list(control_names or [])
        if ocr and digits > len(ocr) // 3 and len(controls) <= 2:
            return "chart"
        if not ocr.strip() and not controls:
            return "photo"
        return "unknown"
    except Exception:  # noqa: BLE001 — classification never breaks a describe
        return "unknown"


_NUMBER_RE = _re.compile(r"[-+]?\d[\d,]*\.?\d*\s*%?")
_QUOTED_RE = _re.compile(r'"([^"]{2,80})"|\'([^\']{2,80})\'')
_UNCERTAIN_RE = _re.compile(r"\[unclear|\[illegible", _re.IGNORECASE)


def _grounding_claims(text: str) -> list[str]:
    """The checkable claims in a VLM answer: every number (with
    an optional % sign) and every quoted span. Short numbers
    (years, counts) and quoted names are the claims a VLM
    invents most; prose around them is not checked."""
    claims: list[str] = []
    for match in _NUMBER_RE.finditer(text or ""):
        claims.append(match.group(0).strip())
    for match in _QUOTED_RE.finditer(text or ""):
        claims.append(match.group(1) or match.group(2))
    return claims


def _normalise_number(value: str) -> str:
    """One canonical form for a number claim, so "42,", "42."
    (prose punctuation the claim regex swallows) and "42\n"
    (the OCR line ending the same regex swallows) all compare
    equal to the OCR's "42". Commas and spaces are dropped
    ("1,000" == "1000"), a trailing % is dropped ("42%" == "42"),
    and trailing full stops are dropped — but an interior dot
    survives, so "3.14" never becomes "314"."""
    cleaned = (value or "").strip().replace(",", "").replace(" ", "")
    return cleaned.rstrip("%").rstrip(".").strip()


def check_grounding(text: str, ocr_text: str = "",
                    control_names=None, kind: str = "generic") -> dict:
    """Ground a VLM answer against the OCR text + control names
    (the D3 rule, reusing screen_qa._score's token overlap for
    name claims and normalised containment for numbers).

    Returns {"grounded": bool, "grounding_fraction": float,
    "ungrounded_claims": [str], "note": str}. A claim is
    grounded when its number appears in the OCR text (commas /
    % ignored) or its quoted span overlaps an OCR line or a
    control name by token overlap. Handwriting is the stated
    exception (D5): OCR cannot ground a transcription it could
    not read, so the check is relaxed — the answer is never
    marked grounded on OCR evidence, and the note says the
    uncertainty marking in the text is the backstop instead.

    No claims at all (a prose description with no numbers or
    quotes) is grounded-vacuous: grounded True, fraction 1.0,
    note says so — there was nothing to check, not a pass the
    model earned."""
    t0 = time.monotonic()
    controls = [str(c) for c in (control_names or [])]
    ocr = str(ocr_text or "")
    if kind == "handwriting":
        uncertain = bool(_UNCERTAIN_RE.search(text or ""))
        return {
            "grounded": False,
            "grounding_fraction": 0.0,
            "ungrounded_claims": [],
            "note": ("handwriting — OCR cannot ground a transcription "
                     "it could not read; the answer is spoken with its "
                     "uncertainty marks, never as certain fact"
                     + (" (uncertain words are marked)" if uncertain
                        else " (no uncertain words were marked)")),
            "grounding_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }
    claims = _grounding_claims(text or "")
    if not claims:
        return {
            "grounded": True,
            "grounding_fraction": 1.0,
            "ungrounded_claims": [],
            "note": "no checkable claims (no numbers or quoted names)",
            "grounding_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }
    try:
        from .screen_qa import _score as _overlap
    except Exception:  # noqa: BLE001 — scorer unreadable: numbers only
        _overlap = None
    ocr_lines = [ln for ln in ocr.splitlines() if ln.strip()]
    ocr_numbers = {_normalise_number(m.group(0))
                   for m in _NUMBER_RE.finditer(ocr)}
    ungrounded: list[str] = []
    for claim in claims:
        norm = _normalise_number(claim)
        if _NUMBER_RE.fullmatch(claim.strip()):
            if norm and norm in ocr_numbers:
                continue
            ungrounded.append(claim)
            continue
        # A quoted span: grounded when its tokens overlap any
        # OCR line or control name (the _score rule).
        if _overlap is not None:
            from .screen_qa import _tokens as _tok
            tokens = _tok(claim)
            if tokens and any(
                    _overlap(tokens, line) > 0
                    for line in ocr_lines + controls):
                continue
        elif claim.lower() in ocr.lower():
            continue
        ungrounded.append(claim)
    grounded_count = len(claims) - len(ungrounded)
    fraction = round(grounded_count / len(claims), 3) if claims else 1.0
    return {
        "grounded": not ungrounded,
        "grounding_fraction": fraction,
        "ungrounded_claims": ungrounded,
        "note": (f"{grounded_count}/{len(claims)} claims grounded in "
                 f"OCR/control text" if ungrounded else
                 "every quoted number/name appears in the OCR text "
                 "or control names"),
        "grounding_ms": round((time.monotonic() - t0) * 1000.0, 1),
    }


def describe_image(image_bytes: bytes, question: str = "",
                   kind: str | None = None, ocr_text: str = "",
                   control_names=None,
                   cloud_describe=None) -> dict:
    """The ONE describe seam (17.1 D1): bytes in, meaning out,
    with provenance + grounding on every answer. Screen bytes
    and file bytes are the same input — Phases 19.11/20.3 call
    this on file bytes; the screen path calls it on a capture.

    Ladder (17.1 §1c): kind (classify when not given) -> local
    meaning (Qwen3-VL, or Granite-Docling for the document kind)
    -> grounding check (D3) -> cloud meaning last rung only
    (``cloud_describe`` — an injected callable taking
    (image_bytes, prompt) and returning (text, error); the
    production wiring supplies the Gemini understanding call;
    None means no cloud rung exists here and the ladder ends
    honestly). Every answer carries {rung, kind, grounded,
    grounding_fraction, ungrounded_claims, timings}.

    Rungs: "local-vlm" | "local-document" | "cloud" |
    "ocr-only" (local + cloud both unavailable — the OCR text is
    the answer, labelled as such) | "cannot-tell" (nothing could
    answer). A VLM answer whose numbers are ALL ungrounded while
    the OCR text holds numbers is refused: the OCR text is
    spoken instead, with the conflict named (D3). An answer with
    SOME ungrounded claims is hedged ("the picture seems to
    show…"), never spoken as fact. Never raises."""
    t0 = time.monotonic()
    base: dict = {"engine": "describe-image", "model": "qwen3-vl-2b",
                  "question": question or ""}
    timings: dict = {}

    def _fail(reason: str, detail: str, rung: str = "cannot-tell",
              **extra) -> dict:
        out = {**base, "ok": False, "reason": reason, "detail": detail,
               "rung": rung, "kind": kind_resolved,
               "grounded": False, "grounding_fraction": 0.0,
               "ungrounded_claims": [],
               "elapsed_s": round(time.monotonic() - t0, 3),
               "timings": timings}
        out.update(extra)
        return out

    if not image_bytes:
        kind_resolved = kind or "unknown"
        return _fail("empty-image", "No image bytes were supplied.")
    kind_resolved = (str(kind or "").strip().lower()
                     or classify_kind(question, ocr_text, control_names))
    if kind_resolved not in KINDS:
        kind_resolved = "unknown"
    base["kind"] = kind_resolved
    prompt_kind = kind_resolved if kind_resolved != "unknown" else "generic"
    prompt = KIND_PROMPTS[prompt_kind]
    if question and question.strip():
        prompt = (prompt + "\nThe user asked: "
                  + str(question).strip())

    # Rung 3 — local meaning. Document kind goes to Granite
    # first (its own prompt); anything else goes to Qwen3-VL.
    local: dict | None = None
    if kind_resolved == "document":
        t_gr = time.monotonic()
        local = read_page(image_bytes)
        timings["granite_ms"] = round((time.monotonic() - t_gr) * 1000.0, 1)
        if not local.get("ok"):
            # Granite missing/failed: fall through to Qwen3-VL
            # with the document prompt rather than failing.
            t_v = time.monotonic()
            local = describe(image_bytes, prompt)
            timings["vlm_ms"] = round((time.monotonic() - t_v) * 1000.0, 1)
            local_rung = "local-vlm"
        else:
            local_rung = "local-document"
    else:
        t_v = time.monotonic()
        local = describe(image_bytes, prompt)
        timings["vlm_ms"] = round((time.monotonic() - t_v) * 1000.0, 1)
        local_rung = "local-vlm"

    if isinstance(local, dict) and local.get("ok"):
        text = str(local.get("text") or "").strip()
        if text:
            ground = check_grounding(text, ocr_text, control_names,
                                     kind=kind_resolved)
            timings["grounding_ms"] = ground.get("grounding_ms", 0.0)
            if kind_resolved == "handwriting":
                # D5: the transcription is spoken with its
                # uncertainty marks; grounding is relaxed by
                # design and the note says so.
                return {**base, "ok": True, "text": text,
                        "rung": local_rung,
                        "grounded": False,
                        "grounding_fraction": 0.0,
                        "ungrounded_claims": [],
                        "grounding_note": ground["note"],
                        "confidence": ("low" if _UNCERTAIN_RE.search(text)
                                     else "medium"),
                        "elapsed_s": round(time.monotonic() - t0, 3),
                        "inference_s": local.get("inference_s"),
                        "timings": timings}
            if not ground["grounded"]:
                ocr_numbers = {_normalise_number(m.group(0)) for m in
                               _NUMBER_RE.finditer(str(ocr_text or ""))}
                vlm_numbers = [_normalise_number(m.group(0)) for m in
                               _NUMBER_RE.finditer(text)]
                no_number_grounded = (
                    bool(ocr_numbers) and bool(vlm_numbers)
                    and not any(n in ocr_numbers for n in vlm_numbers))
                if no_number_grounded:
                    # D3 contradiction: the VLM's numbers are all
                    # absent from the OCR text while the OCR text
                    # holds numbers — refuse the VLM text, speak
                    # the OCR text, name the conflict.
                    return _fail(
                        "grounding-refused",
                        ("The vision model's numbers do not match the "
                         "text on screen — refusing its answer and "
                         "falling back to the on-screen text."),
                        rung="ocr-only",
                        text=(str(ocr_text).strip() or
                              "I can read the text on screen, but the "
                              "vision model's reading disagrees with "
                              "it, so I am not guessing."),
                        grounding_note=ground["note"],
                        ungrounded_claims=ground["ungrounded_claims"],
                        confidence="low")
                hedged = ("The picture seems to show: " + text)
                return {**base, "ok": True, "text": hedged,
                        "rung": local_rung,
                        "grounded": False,
                        "grounding_fraction": ground["grounding_fraction"],
                        "ungrounded_claims": ground["ungrounded_claims"],
                        "grounding_note": ground["note"],
                        "confidence": "medium",
                        "elapsed_s": round(time.monotonic() - t0, 3),
                        "inference_s": local.get("inference_s"),
                        "timings": timings}
            return {**base, "ok": True, "text": text,
                    "rung": local_rung,
                    "grounded": True,
                    "grounding_fraction": ground["grounding_fraction"],
                    "ungrounded_claims": [],
                    "grounding_note": ground["note"],
                    "confidence": "high",
                    "elapsed_s": round(time.monotonic() - t0, 3),
                    "inference_s": local.get("inference_s"),
                    "timings": timings}
    local_reason = (str((local or {}).get("reason") or "local-vlm-unavailable")
                    + ": " + str((local or {}).get("detail") or ""))

    # Rung 5 — cloud meaning, last rung only, when a callable
    # was supplied. Signed-out / no callable ends the ladder
    # honestly below.
    if cloud_describe is not None:
        t_c = time.monotonic()
        try:
            cloud_text, cloud_error = cloud_describe(image_bytes, prompt)
        except Exception as exc:  # noqa: BLE001 — cloud failure is a record
            cloud_text, cloud_error = None, str(exc)
        timings["cloud_ms"] = round((time.monotonic() - t_c) * 1000.0, 1)
        if cloud_text and str(cloud_text).strip():
            text = str(cloud_text).strip()
            ground = check_grounding(text, ocr_text, control_names,
                                     kind=kind_resolved)
            timings["grounding_ms"] = ground.get("grounding_ms", 0.0)
            if not ground["grounded"]:
                # The D3 rule applies to the cloud rung exactly as
                # to the local one: a cloud answer whose numbers
                # are ALL absent from the OCR text while the OCR
                # text holds numbers is refused, not hedged.
                ocr_numbers = {_normalise_number(m.group(0)) for m in
                               _NUMBER_RE.finditer(str(ocr_text or ""))}
                cloud_numbers = [_normalise_number(m.group(0)) for m in
                                 _NUMBER_RE.finditer(text)]
                if (bool(ocr_numbers) and bool(cloud_numbers)
                        and not any(n in ocr_numbers
                                    for n in cloud_numbers)):
                    return _fail(
                        "grounding-refused",
                        ("The cloud model's numbers do not match the "
                         "text on screen — refusing its answer and "
                         "falling back to the on-screen text."),
                        rung="ocr-only",
                        text=(str(ocr_text).strip() or
                              "I can read the text on screen, but the "
                              "cloud model's reading disagrees with "
                              "it, so I am not guessing."),
                        grounding_note=ground["note"],
                        ungrounded_claims=ground["ungrounded_claims"],
                        confidence="low")
            hedged = ("" if ground["grounded"] else
                      "The picture seems to show: ")
            return {**base, "ok": True, "text": hedged + text,
                    "rung": "cloud",
                    "grounded": ground["grounded"],
                    "grounding_fraction": ground["grounding_fraction"],
                    "ungrounded_claims": ground["ungrounded_claims"],
                    "grounding_note": (ground["note"]
                                       + " (from the cloud model)"),
                    "confidence": ("high" if ground["grounded"]
                                   else "medium"),
                    "elapsed_s": round(time.monotonic() - t0, 3),
                    "timings": timings}
        cloud_reason = str(cloud_error or "cloud rung failed")
    else:
        cloud_reason = ("no cloud rung in this path (signed out, or the "
                        "caller supplies no cloud describe)")

    # The ladder ends: OCR text if there is any, else an honest
    # cannot-tell. Never a guessed meaning.
    if str(ocr_text or "").strip():
        return {**base, "ok": True,
                "text": str(ocr_text).strip(),
                "rung": "ocr-only",
                "grounded": True,
                "grounding_fraction": 1.0,
                "ungrounded_claims": [],
                "grounding_note": ("local vision unavailable ("
                                   + local_reason.strip() + "); cloud: "
                                   + cloud_reason + " — the on-screen "
                                   "text is all there is"),
                "confidence": "medium",
                "elapsed_s": round(time.monotonic() - t0, 3),
                "timings": timings}
    return _fail("cannot-tell",
                 ("I can't tell from here — local vision unavailable ("
                  + local_reason.strip() + "); cloud: " + cloud_reason
                  + ")."),
                 rung="cannot-tell")
