"""Local vision-language model family of core/voice/local_assets.py (skills split, batch 2)."""
import os
import threading
from collections.abc import Callable
from pathlib import Path
from ..plain_errors import plain_error_text
from ..config import config  # Phase 3 V2: config stays flat
from .. import config_spec
# INTENTIONAL: batch-2 cross-module import (moved family reads local_assets_model).
from .local_assets_model import (
    MODELS_DIR,
    _bundled_child,
    _regular_size,
    _size,
    effective_model,
)
# INTENTIONAL: batch-2 cross-module import (moved family reads local_assets_proxy).
from .local_assets_proxy import (
    download_file,
    sha256_of,
)


VLM_MODEL_FILE = "Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf"


VLM_MMPROJ_FILE = "mmproj-Qwen2.5-VL-3B-Instruct-Q8_0.gguf"


_VLM_REPO = "ggml-org/Qwen2.5-VL-3B-Instruct-GGUF"


VLM_MODEL_URL = (
    f"https://huggingface.co/{_VLM_REPO}/resolve/main/{VLM_MODEL_FILE}")


VLM_MMPROJ_URL = (
    f"https://huggingface.co/{_VLM_REPO}/resolve/main/{VLM_MMPROJ_FILE}")


VLM_MODEL_SHA256 = (
    "d02fe9b69ad8cadbbd228e387667af66612c44bed29ffc8eb1e7caf9ac486c12")


VLM_MMPROJ_SHA256 = (
    "980c9b2f78c04e6cff93d277ada09e768394f112d75db3b4e9dea8a69f9fb904")


MIN_VLM_MODEL_BYTES = 1_500_000_000


MIN_VLM_MMPROJ_BYTES = 500_000_000


# ---------------------------------------------------------------------------
# Phase 17.1 (R-17.1, option A) — the Qwen3-VL-2B pair is the
# provisioned VLM now. ensure_vlm_assets flipped to it; the
# Qwen2.5-VL pair above stays as the legacy fallback (the frame
# path still drives it when no Qwen3-VL weights are on disk).
#
# Verified 2026-12-05 from the Hugging Face API (tree/main):
# the ggml-org repo ships ONLY the Q8_0 quant — the Q4_K_M model
# lives in lmstudio-community. The provisionable pair matches
# the tree's preferred filenames (Q4_K_M model + Q8_0 mmproj),
# 1,552,462,912 bytes (~1.45 GB) total, each file SHA-256-pinned
# from its LFS oid. The ggml-org Q8_0 model (1,834,427,296 bytes)
# is the NOT-provisioned alternative (pair ~2.12 GB).
# ---------------------------------------------------------------------------

QWEN3_VL_MODEL_FILE = "Qwen3-VL-2B-Instruct-Q4_K_M.gguf"
QWEN3_VL_MMPROJ_FILE = "mmproj-Qwen3-VL-2B-Instruct-Q8_0.gguf"

_QWEN3_VL_MODEL_REPO = "lmstudio-community/Qwen3-VL-2B-Instruct-GGUF"
_QWEN3_VL_MMPROJ_REPO = "ggml-org/Qwen3-VL-2B-Instruct-GGUF"

QWEN3_VL_MODEL_URL = (
    f"https://huggingface.co/{_QWEN3_VL_MODEL_REPO}/resolve/main/"
    f"{QWEN3_VL_MODEL_FILE}")
QWEN3_VL_MMPROJ_URL = (
    f"https://huggingface.co/{_QWEN3_VL_MMPROJ_REPO}/resolve/main/"
    f"{QWEN3_VL_MMPROJ_FILE}")

# LFS SHA-256 pins (Hugging Face API, 2026-12-05).
QWEN3_VL_MODEL_SHA256 = (
    "c58d0e9dabbd77b4e78f3b5e8bf761ed2e2dd5a491bd68558c426ea57a306c33")
QWEN3_VL_MMPROJ_SHA256 = (
    "69066c8f279ec85ff48ab4059f6ebba0d2932ca57667f2bbdac7d9805bca9e7b")

QWEN3_VL_MODEL_BYTES = 1_107_409_856
QWEN3_VL_MMPROJ_BYTES = 445_053_056
QWEN3_VL_PAIR_BYTES = QWEN3_VL_MODEL_BYTES + QWEN3_VL_MMPROJ_BYTES

MIN_QWEN3_VL_MODEL_BYTES = 1_000_000_000
MIN_QWEN3_VL_MMPROJ_BYTES = 200_000_000

# ---------------------------------------------------------------------------
# Granite-Docling-258M-ONNX snapshot (Phase 17.1, same R-17.1
# mechanism: consented, resumable, pausable, SHA-verified).
# Verified 2026-12-05 from the Hugging Face API (tree/main +
# tree/main/onnx): the six files core/vision_backend.py expects
# total 1,263,876,953 bytes (~1.18 GiB); the two meta files are
# plain git blobs, not LFS, so no content SHA-256 exists for
# them — the provisioner verifies them by presence + JSON parse.
# ---------------------------------------------------------------------------

GRANITE_REPO = "onnx-community/granite-docling-258M-ONNX"
GRANITE_DIR_NAME = "granite-docling-258M-ONNX"
# (relative path, bytes, LFS SHA-256) per file, in download order.
GRANITE_FILES = (
    ("onnx/vision_encoder.onnx", 296_983,
     "6e36ea30b1d36caf50ef040c98529796477be614e2b6b89a70afefb5b4a5d394"),
    ("onnx/vision_encoder.onnx_data", 374_043_648,
     "f7ffa6adbcd3ba15c3419b65497a096dd6e2bd4e7a6dc739a196e603a6400318"),
    ("onnx/embed_tokens.onnx", 434,
     "5af180e9c14c139924a7f897df8551d6aa24d603168c5055a362c82f6bf71c9f"),
    ("onnx/embed_tokens.onnx_data", 231_211_008,
     "f744cb8c703d491791f13dc1167aa646308adb98a55ffee6634de4dd76c6a7f0"),
    ("onnx/decoder_model_merged.onnx", 202_896,
     "38773bc6f81b1436e83531f7050ede3b348ad4ca5c15b2ba1eb29a3563136c86"),
    ("onnx/decoder_model_merged.onnx_data", 658_121_984,
     "a4880a20e87b0f431d85388b9a2562980399bbee4c7752b58d55c31b2f53d31c"),
)
GRANITE_META_FILES = ("config.json", "preprocessor_config.json")
GRANITE_TOTAL_BYTES = sum(size for _path, size, _sha in GRANITE_FILES) \
    + 1819 + 486


def vlm_paths() -> tuple[Path, Path]:
    """The RESOLVED VLM (model, mmproj) paths: per file, the
    bundled install copy wins when it clears the readiness floor
    (the kokoro_paths pattern), else the downloaded copy under
    data/models."""
    model = MODELS_DIR / VLM_MODEL_FILE
    mmproj = MODELS_DIR / VLM_MMPROJ_FILE
    bundled_dir = _bundled_child("models")
    if bundled_dir is not None:
        if _size(bundled_dir / VLM_MODEL_FILE) > MIN_VLM_MODEL_BYTES:
            model = bundled_dir / VLM_MODEL_FILE
        if _size(bundled_dir / VLM_MMPROJ_FILE) > MIN_VLM_MMPROJ_BYTES:
            mmproj = bundled_dir / VLM_MMPROJ_FILE
    return model, mmproj


def download_vlm_paths() -> tuple[Path, Path]:
    """Where VLM (re)downloads land: always data/models — the
    install tree is never written."""
    return (MODELS_DIR / VLM_MODEL_FILE, MODELS_DIR / VLM_MMPROJ_FILE)


def vlm_ready() -> bool:
    """Both halves of the pair are on disk and clear their size
    floors — a model without its mmproj (or vice versa) cannot
    see, so the pair is ready together or not at all."""
    model, mmproj = vlm_paths()
    return (
        _gguf_file_ready(model, MIN_VLM_MODEL_BYTES)
        and _gguf_file_ready(mmproj, MIN_VLM_MMPROJ_BYTES)
    )


def _gguf_file_ready(path, floor) -> bool:
    import stat as _stat

    try:
        info = path.lstat()
        if path.is_symlink() or not _stat.S_ISREG(info.st_mode):
            return False
        if info.st_size <= floor:
            return False
        with open(path, "rb") as handle:
            return handle.read(4) == b"GGUF"
    except OSError:
        return False


def vlm_explicit_pick() -> bool:
    """The user's explicit VLM pick: the spec value
    (config.local_vlm / env LOCAL_VLM) — truthy spellings only
    (1/true/yes/on), the config._env_bool contract. This is the
    Settings explicit-pick field the tier gate honours below the
    Quality tier."""
    raw = config_spec.env("LOCAL_VLM")
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def vlm_tier_allowed() -> bool:
    """Whether VLM provisioning may run on this machine: the
    effective brain tier is Quality, or the user explicitly
    picked the asset. Below that, NEVER — a Lite/Balanced install
    must not wake up to a surprise ~2.8 GB download."""
    if vlm_explicit_pick():
        return True
    try:
        return effective_model().get("tier") == "quality"
    except Exception:  # noqa: BLE001 — a broken probe is a refusal
        return False


def vlm_status() -> dict:
    """One read-only snapshot for the doctor / Settings:
    {"ready", "allowed", "tier", "explicit_pick", "model_file",
    "mmproj_file"}. Pure reads; never raises."""
    try:
        tier = effective_model().get("tier")
    except Exception:  # noqa: BLE001
        tier = None
    model, mmproj = vlm_paths()
    return {
        "ready": vlm_ready(),
        "allowed": vlm_tier_allowed(),
        "tier": tier,
        "explicit_pick": vlm_explicit_pick(),
        "model_file": model.name,
        "mmproj_file": mmproj.name,
    }


def qwen3_vlm_paths() -> tuple[Path, Path]:
    """The RESOLVED Qwen3-VL-2B (model, mmproj) paths: the same
    resolution core/vision_backend.qwen3_vlm_paths() performs
    (bundled install copy, then data/models, then the
    VYUK_VISION_MODELS_DIR override) — re-exported here so the
    provisioner and the status read agree on where the pair
    lives. Never raises: an unresolvable pair is the data/models
    paths (missing)."""
    try:
        from ..vision_backend import qwen3_vlm_paths as _resolve

        model, mmproj, _missing = _resolve()
        if model is not None and mmproj is not None:
            return model, mmproj
    except Exception:  # noqa: BLE001 — fall through to the defaults
        pass
    return (MODELS_DIR / QWEN3_VL_MODEL_FILE,
            MODELS_DIR / QWEN3_VL_MMPROJ_FILE)


def qwen3_vlm_ready() -> bool:
    """Both halves of the Qwen3-VL-2B pair are on disk and clear
    their size floors."""
    try:
        from ..vision_backend import qwen3_vlm_ready as _ready

        return bool(_ready())
    except Exception:  # noqa: BLE001 — a broken probe is not ready
        return False


def qwen3_vlm_status() -> dict:
    """One read-only snapshot for the doctor / Settings / the
    vision_status tool: {"ready", "allowed", "tier",
    "explicit_pick", "model_file", "mmproj_file",
    "total_bytes"}. Pure reads; never raises."""
    try:
        tier = effective_model().get("tier")
    except Exception:  # noqa: BLE001
        tier = None
    model, mmproj = qwen3_vlm_paths()
    return {
        "ready": qwen3_vlm_ready(),
        "allowed": vlm_tier_allowed(),
        "tier": tier,
        "explicit_pick": vlm_explicit_pick(),
        "model_file": model.name,
        "mmproj_file": mmproj.name,
        "total_bytes": QWEN3_VL_PAIR_BYTES,
    }


def _download_one(url: str, dest: Path, label: str, expected_sha: str,
                  floor: int, emit, cancel_event) -> str | None:
    """Download one pinned file (resumable .part + Range via
    download_file), then SHA-256-verify it. Returns None on
    success, "CANCELLED" when paused, or an error string. A
    mismatch deletes the file (exactly like a corrupt brain).
    Never raises."""
    if dest.is_symlink():
        try:
            dest.unlink()
        except OSError:
            return (f"ERROR: The {label} destination is a link "
                    "that could not be removed. Remove it and "
                    "download again.")
    elif dest.exists() and _regular_size(dest) == 0 \
            and not dest.is_file():
        return (f"ERROR: The {label} destination is not a file. "
                "Remove it and download again.")
    if _regular_size(dest) > floor:
        try:
            if sha256_of(dest) == expected_sha:
                return None
            emit(f"{label} on disk failed its integrity check — "
                 "re-downloading it.")
        except Exception:  # noqa: BLE001 — unreadable: re-download
            pass
    err = download_file(url, dest, emit, label, cancel_event)
    if err == "CANCELLED":
        return "CANCELLED"
    if err is not None:
        return f"ERROR: {err}"
    try:
        if sha256_of(dest) != expected_sha:
            try:
                dest.unlink()
                removed = not dest.exists()
            except OSError:
                removed = False
            if not removed:
                return (f"ERROR: The {label} download arrived "
                        "damaged and the bad file could not be "
                        "removed. Remove it and download again.")
            return (f"ERROR: The {label} download arrived "
                    "damaged, so the bad file was removed. "
                    "Download it again.")
    except Exception as exc:  # noqa: BLE001 — a broken check is an error
        return (f"ERROR: VYUK could not check the {label} "
                "download. " + plain_error_text(exc))
    return None


def _ensure_qwen3_vlm_assets_impl(progress_cb: Callable[[str], None],
                            cancel_event: threading.Event | None = None,
                            consented: bool = False) -> list[str]:
    """Downloads the Qwen3-VL-2B pair when missing — the R-17.1
    option-A provisioner. Returns the progress lines it emitted
    (the same lines go to progress_cb live); never raises.

    The CONSENT rule: an explicit, consented trigger (the
    vision_download tool, or a first describe question the user
    approved) bypasses the tier gate — consent IS the gate, and
    the size (~1.45 GB) is stated at the trigger. The automatic
    pack-run path calls with consented=False, so the tier gate
    still applies there: below Quality without an explicit pick,
    NOT ONE byte is fetched. A completed download is
    SHA-256-verified against the publisher pins above (verified
    2026-12-05); a mismatch deletes the file and reports an
    ERROR line. Pausing (cancel_event) keeps the .part for
    resume — the line says so."""
    lines: list[str] = []

    def emit(line: str):
        lines.append(line)
        try:
            progress_cb(line)
        except Exception:  # noqa: BLE001 — a broken callback must not kill setup
            pass

    if qwen3_vlm_ready():
        emit("Local screen vision (Qwen3-VL-2B) ready.")
        return lines
    if consented is not True and not vlm_tier_allowed():
        tier = None
        try:
            tier = effective_model().get("tier")
        except Exception:  # noqa: BLE001
            pass
        emit(
            "Local screen vision (Qwen3-VL-2B) is a Quality-tier "
            f"extra — not downloading it on the "
            f"{(tier or 'custom')} tier. Screens are still read "
            "with OCR; switch the brain tier to Quality (or pick "
            "the vision model explicitly in Settings) to fetch it.")
        return lines
    model_dest = MODELS_DIR / QWEN3_VL_MODEL_FILE
    mmproj_dest = MODELS_DIR / QWEN3_VL_MMPROJ_FILE
    for url, dest, label, expected_sha, floor in (
            (QWEN3_VL_MODEL_URL, model_dest,
             "vision model (Qwen3-VL-2B)", QWEN3_VL_MODEL_SHA256,
             MIN_QWEN3_VL_MODEL_BYTES),
            (QWEN3_VL_MMPROJ_URL, mmproj_dest,
             "vision projector (mmproj)", QWEN3_VL_MMPROJ_SHA256,
             MIN_QWEN3_VL_MMPROJ_BYTES)):
        err = _download_one(url, dest, label, expected_sha, floor,
                            emit, cancel_event)
        if err == "CANCELLED":
            emit("Download paused — it will resume where it left off.")
            return lines
        if err is not None:
            emit(err)
            return lines
    if qwen3_vlm_ready():
        emit("Local screen vision (Qwen3-VL-2B) ready.")
    else:
        emit("ERROR: The vision model download finished but "
             "the pair is not usable yet - try setup again.")
    return lines


def _ensure_granite_assets_impl(progress_cb: Callable[[str], None],
                          cancel_event: threading.Event | None = None,
                          consented: bool = False) -> list[str]:
    """Downloads the Granite-Docling-258M ONNX snapshot when
    missing — the same R-17.1 mechanism as the Qwen3-VL pair
    (~1.18 GiB, eight files into data/models/
    granite-docling-258M-ONNX/, the layout
    core/vision_backend.granite_dir() reads). The six ONNX files
    are SHA-256-verified against the pins above; the two meta
    files (config.json, preprocessor_config.json) are plain git
    blobs with no content hash available, so they are verified
    by presence + JSON parse. Same consent rule as
    ensure_qwen3_vlm_assets (consented trigger bypasses the
    tier gate; the pack path does not call this at all — the
    document reader is a first-use extra, never a pack step).
    Returns the progress lines; never raises."""
    lines: list[str] = []

    def emit(line: str):
        lines.append(line)
        try:
            progress_cb(line)
        except Exception:  # noqa: BLE001 — a broken callback must not kill setup
            pass

    try:
        from ..vision_backend import granite_ready as _ready
        if _ready():
            emit("Local document reader (Granite-Docling-258M) ready.")
            return lines
    except Exception:  # noqa: BLE001 — a broken probe is "not ready"
        pass
    if consented is not True and not vlm_tier_allowed():
        tier = None
        try:
            tier = effective_model().get("tier")
        except Exception:  # noqa: BLE001
            pass
        emit(
            "Local document reader (Granite-Docling-258M) is a "
            f"Quality-tier extra — not downloading it on the "
            f"{(tier or 'custom')} tier. Switch the brain tier to "
            "Quality (or pick the vision model explicitly in "
            "Settings) to fetch it.")
        return lines
    import json as _json

    base = MODELS_DIR / GRANITE_DIR_NAME
    for rel, _size_b, expected_sha in GRANITE_FILES:
        dest = base / rel
        err = _download_one(
            f"https://huggingface.co/{GRANITE_REPO}/resolve/main/{rel}",
            dest, f"document reader ({rel})", expected_sha, 0,
            emit, cancel_event)
        if err == "CANCELLED":
            emit("Download paused — it will resume where it left off.")
            return lines
        if err is not None:
            emit(err)
            return lines
    for rel in GRANITE_META_FILES:
        dest = base / rel
        for _attempt in range(2):
            if dest.is_symlink() or not dest.is_file():
                if dest.is_symlink():
                    try:
                        dest.unlink()
                    except OSError:
                        pass
                err = download_file(
                    f"https://huggingface.co/{GRANITE_REPO}/resolve/main/{rel}",
                    dest, emit, f"document reader ({rel})", cancel_event)
                if err == "CANCELLED":
                    emit("Download paused — it will resume where it left off.")
                    return lines
                if err is not None:
                    emit(f"ERROR: {err}")
                    return lines
            try:
                if not 0 < _regular_size(dest) <= 1048576:
                    raise ValueError("meta file is not a small file")

                def _no_duplicates(pairs):
                    record = {}
                    for key, value in pairs:
                        if key in record:
                            raise ValueError("duplicate key")
                        record[key] = value
                    return record

                parsed = _json.loads(
                    dest.read_text(encoding="utf-8"),
                    object_pairs_hook=_no_duplicates)
                if not isinstance(parsed, dict):
                    raise ValueError("meta file is not a record")
                break
            except Exception:  # noqa: BLE001 — damaged meta re-downloads once
                try:
                    dest.unlink()
                except OSError:
                    pass
                if _attempt:
                    emit("ERROR: Part of the document reader arrived "
                         "damaged. Download it again.")
                    return lines
    try:
        from ..vision_backend import granite_ready as _ready
        if _ready():
            emit("Local document reader (Granite-Docling-258M) ready.")
        else:
            emit("ERROR: The document reader download finished "
                 "but it is not usable yet - try setup again.")
    except Exception:  # noqa: BLE001 — the lines already say what landed
        emit("ERROR: The document reader download finished "
             "but it could not be checked - try setup again.")
    return lines


# --- Background download state (the embedder's
# request_embedding_model_download pattern, one per kind) ------
_vlm_download_lock = threading.Lock()
_vlm_download_threads: dict[str, threading.Thread] = {}
_vlm_download_state: dict[str, dict] = {}


def vlm_download_status(kind: str = "qwen3") -> dict:
    """One background VLM download's state, for the Doctor /
    Settings / the vision_status tool: {status, error}. Never
    raises. ``kind`` is "qwen3" or "granite"."""
    try:
        with _vlm_download_lock:
            state = _vlm_download_state.get(str(kind or "qwen3"))
            if state is None:
                return {"status": "idle", "error": ""}
            return dict(state)
    except Exception:  # noqa: BLE001 — status is advisory
        return {"status": "idle", "error": ""}


def request_vlm_download(kind: str = "qwen3",
                         progress_cb=None) -> dict:
    """Start a one-time free VLM download on a background daemon
    thread, at most once per kind per process. Never blocks the
    caller, never raises. The trigger IS the consent (the caller
    is the vision_download tool — the user asked for it, and the
    size is stated there); the download is resumable (.part +
    Range) and pausable by killing the .part's owner, and every
    call site says so in its own return value. Returns
    {"started": bool, "status": "idle"|"downloading"|"ready"|
    "failed", "reason": str} — a caller that only wants to KNOW
    whether vision is available reads qwen3_vlm_ready() /
    vlm_download_status() instead."""
    kind = str(kind or "qwen3").strip().lower() \
        if isinstance(kind, str) else ""
    if kind not in ("qwen3", "granite"):
        return {"started": False, "status": "failed",
                "reason": "unknown vision download kind "
                          "(qwen3 or granite)"}
    ready_fn = (qwen3_vlm_ready if kind == "qwen3" else None)
    ensure_fn = (ensure_qwen3_vlm_assets if kind == "qwen3"
                 else ensure_granite_assets)
    size_text = ("~1.45 GB, once" if kind == "qwen3"
                 else "~1.18 GiB, once")
    try:
        if kind == "granite":
            from ..vision_backend import granite_ready as _ready
            if _ready():
                with _vlm_download_lock:
                    _vlm_download_state[kind] = {"status": "ready",
                                                 "error": ""}
                return {"started": False, "status": "ready",
                        "reason": "document reader already on disk"}
        elif ready_fn is not None and ready_fn():
            with _vlm_download_lock:
                _vlm_download_state[kind] = {"status": "ready",
                                             "error": ""}
            return {"started": False, "status": "ready",
                    "reason": "vision model already on disk"}
        with _vlm_download_lock:
            thread = _vlm_download_threads.get(kind)
            if thread is not None and thread.is_alive():
                return {"started": False, "status": "downloading",
                        "reason": "vision download already running"}
            _vlm_download_state[kind] = {"status": "downloading",
                                         "error": ""}

            def _run():
                try:
                    ensure_fn(progress_cb, consented=True)
                    if kind == "qwen3":
                        ok = qwen3_vlm_ready()
                    else:
                        from ..vision_backend import granite_ready
                        ok = granite_ready()
                except Exception as exc:  # noqa: BLE001 — thread must not die loudly
                    ok = False
                    with _vlm_download_lock:
                        _vlm_download_state[kind]["error"] = \
                            plain_error_text(exc)
                with _vlm_download_lock:
                    _vlm_download_state[kind]["status"] = (
                        "ready" if ok else "failed")
                    if not ok and not _vlm_download_state[kind].get(
                            "error"):
                        _vlm_download_state[kind]["error"] = (
                            "vision download failed; it will be "
                            "retried on the next vision_download "
                            "request")

            _vlm_download_threads[kind] = threading.Thread(
                target=_run, name=f"vyuk-vlm-download-{kind}",
                daemon=True)
            _vlm_download_threads[kind].start()
            return {"started": True, "status": "downloading",
                    "reason": f"vision model downloading in the "
                              f"background ({size_text}); screen "
                              "understanding turns on when it lands"}
    except Exception as exc:  # noqa: BLE001 — a download that cannot start is "failed", never a crash
        with _vlm_download_lock:
            _vlm_download_state[kind] = {"status": "failed",
                                         "error": plain_error_text(exc)}
        return {"started": False, "status": "failed",
                "reason": "Vision download could not start. "
                          + plain_error_text(exc)}


def ensure_vlm_assets(progress_cb: Callable[[str], None],
                      cancel_event: threading.Event | None = None
                      ) -> list[str]:
    """Phase 17.1 (R-17.1 A): the provisioner flipped to the
    Qwen3-VL-2B pair — this entry now delegates to
    ensure_qwen3_vlm_assets (consented=False, so the pack-run
    tier gate still applies here). The Qwen2.5-VL pair is the
    legacy fallback only: its files, hashes and vlm_paths() stay
    for machines that already have it, but nothing downloads it
    any more. Returns the progress lines; never raises."""
    return ensure_qwen3_vlm_assets(progress_cb, cancel_event,
                                   consented=False)


def _fetch_vlm_model(emit: Callable[[str], None],
                     cancel_event: threading.Event | None = None) -> None:
    """The pack-run VLM step (called from
    _ensure_local_assets_serialized): fetch the pair ONLY when
    the tier gate allows it; on any other tier this step is
    silent — a Lite/Balanced setup run has nothing to say about
    an extra it will never download. Failures arrive as the
    lines ensure_vlm_assets emits; this wrapper never raises
    and never turns them into pack failures (OCR covers screens
    without the VLM — the wake/Piper note posture)."""
    try:
        if vlm_ready():
            emit("Local screen vision (Qwen2.5-VL-3B) ready.")
        elif vlm_tier_allowed():
            ensure_vlm_assets(emit, cancel_event)
    except Exception:  # noqa: BLE001 — the VLM is an extra, never a blocker
        pass


_QWEN3_ENSURE_LOCK = threading.Lock()
_GRANITE_ENSURE_LOCK = threading.Lock()


def ensure_qwen3_vlm_assets(progress_cb: Callable[[str], None],
                            cancel_event: threading.Event | None = None,
                            consented: bool = False) -> list[str]:
    with _QWEN3_ENSURE_LOCK:
        return _ensure_qwen3_vlm_assets_impl(
            progress_cb, cancel_event, consented=consented)


def ensure_granite_assets(progress_cb: Callable[[str], None],
                          cancel_event: threading.Event | None = None,
                          consented: bool = False) -> list[str]:
    with _GRANITE_ENSURE_LOCK:
        return _ensure_granite_assets_impl(
            progress_cb, cancel_event, consented=consented)
