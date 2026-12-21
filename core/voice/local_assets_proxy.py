"""Proxy + download-transport family (SKILLS SPLIT PHASE B, local_assets batch 1).

System-proxy routing, mirror fallback, zip-bomb caps, integrity hashes,
and the download_file / _download_once transport, split out of
core/voice/local_assets.py. The facade (local_assets.py) re-exports
every name here; behaviour is unchanged.
"""

import hashlib
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

# INTENTIONAL: cross-module imports (proxy -> model; acyclic).
from ..plain_errors import plain_error_text
from .local_assets_model import _size, model_tier_for

WAKE_MODEL_NAME = "vosk-model-small-en-us-0.15"


PIPER_VOICE_FILE = "en_US-amy-medium.onnx"


DOWNLOAD_SHA256 = {
    "kokoro-v1.0.onnx":
        "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "voices-v1.0.bin":
        "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
    f"{WAKE_MODEL_NAME}.zip":
        "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498",
    PIPER_VOICE_FILE:
        "b3a6e47b57b8c7fbe6a0ce2518161a50f59a9cdd8a50835c02cb02bdd6206c18",
    f"{PIPER_VOICE_FILE}.json":
        "95a23eb4d42909d38df73bb9ac7f45f597dbfcde2d1bf9526fdeaf5466977d77",
}


_CHUNK_BYTES = 1024 * 1024               # 1 MB streaming chunks


_DOWNLOAD_TIMEOUT_S = 60                 # per socket operation, not total


def _human_size(num_bytes: int) -> str:
    if isinstance(num_bytes, bool):
        num_bytes = 0
    try:
        num_bytes = int(num_bytes)
    except (TypeError, ValueError, OverflowError):
        num_bytes = 0
    num_bytes = min(max(num_bytes, 0), 1 << 62)
    if num_bytes >= 1_000_000_000:
        return f"{num_bytes / 1_000_000_000:.1f} GB"
    if num_bytes >= 1_000_000:
        return f"{num_bytes / 1_000_000:.0f} MB"
    if num_bytes >= 1000:
        return f"{num_bytes / 1000:.0f} KB"
    return f"{num_bytes} B"


_HF_PRIMARY_HOST = "huggingface.co"


_HF_MIRROR_HOST = "hf-mirror.com"


HF_MIRROR_BASE = "https://hf-mirror.com"


def _merged_proxies() -> dict[str, str]:
    try:
        from ..senses_wifi import _clean_proxies

        return _clean_proxies()
    except Exception:
        return {}


def _usable_proxy(value) -> str | None:
    try:
        from ..senses_wifi import _usable_proxy as _shared

        return _shared(value)
    except Exception:
        return None


def _proxy_description(clean: dict[str, str]) -> str | None:
    for scheme in ("https", "http"):
        value = clean.get(scheme)
        if not value:
            continue
        try:
            parts = urllib.parse.urlsplit(value)
            host = parts.hostname or ""
            port = parts.port
        except Exception:
            continue
        if host:
            return f"{host}:{port}" if port else host
    return None


def _build_opener(url: str | None = None) -> tuple[object, str | None]:
    try:
        from ..senses_wifi import (_BypassProxyHandler,
                                   _GuardedRedirectHandler,
                                   _clean_proxies, _proxy_for_url)

        clean = _clean_proxies()
        if url is not None and not _proxy_for_url(url):
            clean = {}
        redirect = _GuardedRedirectHandler(lambda target: None)
        if clean:
            return (urllib.request.build_opener(
                        _BypassProxyHandler(clean), redirect),
                    _proxy_description(clean))
        return (urllib.request.build_opener(
                    urllib.request.ProxyHandler({}), redirect), None)
    except Exception:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({})), None


def _open_response(req, opener, timeout: float):
    """Opens `req` through `opener` — the single network seam of the
    download path (tests substitute it to point huggingface.co and
    hf-mirror.com at local servers; production code just dials)."""
    return opener.open(req, timeout=timeout)


def _mirror_variant(url: str) -> str | None:
    """The hf-mirror.com twin of a huggingface.co URL — identical
    path and bytes, different host — or None when `url` is not a
    huggingface.co URL (GitHub release downloads, the Kokoro voice
    files, have no mirror twin and are not rewritten)."""
    try:
        parts = urllib.parse.urlsplit(url)
    except Exception:  # noqa: BLE001
        return None
    if (parts.hostname or "") != _HF_PRIMARY_HOST:
        return None
    return urllib.parse.urlunsplit(
        (parts.scheme or "https", _HF_MIRROR_HOST, parts.path,
         parts.query, parts.fragment)
    )


def _arm_hf_mirror() -> bool:
    """Points the Hugging Face hub library at hf-mirror.com for a
    retry (the Whisper weights fetch, which huggingface_hub performs
    itself). Returns False when HF_ENDPOINT is already set — that is
    the user's own endpoint choice and it wins. Best-effort: sets the
    env var (future imports honour it) AND patches
    huggingface_hub.constants in place when the library is already
    imported in this process, because the constant is frozen at
    import time; if neither takes effect, the retry still runs and
    simply uses the original endpoint until the next app start."""
    if (os.environ.get("HF_ENDPOINT") or "").strip():
        return False
    os.environ["HF_ENDPOINT"] = HF_MIRROR_BASE
    try:
        import huggingface_hub.constants as _hf_constants

        _hf_constants.HF_ENDPOINT = HF_MIRROR_BASE
    except Exception:  # noqa: BLE001 — env var is set; that may be enough
        pass
    return True


def sha256_of(path: Path) -> str:
    """Streaming SHA-256 hex digest of a file — read in 1 MB chunks,
    so even a 5 GB brain file is hashed in constant memory."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


ZIP_MAX_UNCOMPRESSED_BYTES = 10_000_000_000   # 10 GB total output


ZIP_MAX_COMPRESSION_RATIO = 100.0             # uncompressed / archive size


ZIP_MAX_MEMBERS = 10_000                      # member count


def zip_bomb_refusal(infos, archive_bytes: int) -> str | None:
    """The zip-bomb refusal for an archive, or None when it is
    within the caps (v5.47, programme item 18).

    `infos` is the archive's ZipInfo list (zf.infolist()) and
    `archive_bytes` the archive file's own size on disk. The
    check is pure header arithmetic — total uncompressed size,
    compression ratio, member count — so it runs BEFORE any
    member is extracted and costs nothing. The refusal message
    carries the actual numbers next to the caps, so a refused
    archive can be judged from the log line alone. Never raises:
    an unreadable header is the caller's corrupt-zip path, not a
    bomb verdict, so surprises here degrade to None."""
    try:
        members = list(infos)
        sizes = []
        for info in members:
            size = getattr(info, "file_size", 0) or 0
            if isinstance(size, bool) or not isinstance(size, int) \
                    or size < 0:
                return ("Refused: this archive has an unreadable "
                        "member size - nothing was extracted")
            sizes.append(size)
        total = sum(sizes)
        if isinstance(archive_bytes, bool) \
                or not isinstance(archive_bytes, int) \
                or archive_bytes < 0:
            archive_bytes = 0
        count = len(members)
        if archive_bytes and archive_bytes > 0:
            ratio = total / archive_bytes
        else:
            ratio = float("inf") if total > 0 else 0.0
    except Exception:  # noqa: BLE001 — see docstring (caller's path)
        return None
    if (total <= ZIP_MAX_UNCOMPRESSED_BYTES
            and ratio <= ZIP_MAX_COMPRESSION_RATIO
            and count <= ZIP_MAX_MEMBERS):
        return None
    ratio_text = (f"{ratio:.1f}" if ratio != float("inf") else "inf")
    return (
        "Refused: this archive exceeds the zip-bomb safety caps "
        f"({count} members, cap {ZIP_MAX_MEMBERS}; "
        f"{total} bytes uncompressed, cap "
        f"{ZIP_MAX_UNCOMPRESSED_BYTES} bytes; compression ratio "
        f"{ratio_text}, cap {ZIP_MAX_COMPRESSION_RATIO:g}) — "
        "nothing was extracted"
    )


def _tier_sha256(dest: Path) -> str | None:
    """The expected SHA-256 for a download destination, or None when
    no hash is on record. Sources, in order: the three tier brain
    files (MODEL_TIERS — the single runtime source of truth for
    those), then DOWNLOAD_SHA256 (v5.47, programme item 17 — the
    Kokoro pair, the Vosk wake zip, and the Piper voice + config,
    keyed by destination filename). This one lookup is what the
    _download_once integrity gate consults, so every pinned asset
    is verified by the same gate. A custom model the user placed
    by hand has no hash on record, so its downloads skip
    verification (the size floors still apply)."""
    found = model_tier_for(dest.name)
    if found:
        value = found[1].get("sha256")
    else:
        value = next((pin for name, pin in DOWNLOAD_SHA256.items()
                      if name.casefold() == dest.name.casefold()), None)
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    if len(value) != 64 or any(c not in "0123456789abcdef"
                                for c in value):
        return None
    return value


_INTEGRITY_PREFIX = "INTEGRITY::"


def _integrity_error(result) -> str | None:
    """The plain error text when `result` is a sentinel-marked
    integrity failure, else None."""
    if isinstance(result, str) and result.startswith(_INTEGRITY_PREFIX):
        return result[len(_INTEGRITY_PREFIX):]
    return None


def _known_download_bytes(dest: Path) -> int | None:
    """The size a download is known to need before any header
    arrives, or None when nothing on record says. The tier brain
    files carry one (MODEL_TIERS "gb", decimal GB) and the vision
    pair / document-reader files carry exact recorded sizes in
    local_assets_vlm — the multi-GB downloads where refusing
    before the socket opens matters most. Every other asset
    learns its total from the response Content-Length in
    _download_once instead; a total that stays unknown there
    means no preflight refusal, never a refusal on an invented
    number."""
    found = model_tier_for(dest.name)
    if found:
        try:
            gb = float(found[1].get("gb") or 0)
        except (TypeError, ValueError, OverflowError):
            return None
        if gb != gb or abs(gb) == float("inf") or gb <= 0 \
                or gb > 100000:
            return None
        return int(gb * 1_000_000_000)
    try:
        from . import local_assets_vlm as _vlm

        known = {
            _vlm.QWEN3_VL_MODEL_FILE: _vlm.QWEN3_VL_MODEL_BYTES,
            _vlm.QWEN3_VL_MMPROJ_FILE: _vlm.QWEN3_VL_MMPROJ_BYTES,
        }
        for rel, size, _sha in _vlm.GRANITE_FILES:
            known[Path(rel).name] = size
        value = next((size for name, size in known.items()
                      if name.casefold() == dest.name.casefold()), None)
        return int(value) if value and int(value) > 0 else None
    except Exception:  # noqa: BLE001 — unknown size: header gate decides
        return None


def _exact_download_bytes(dest: Path) -> int | None:
    if model_tier_for(dest.name):
        return None
    return _known_download_bytes(dest)


def _preflight_refusal(dest: Path, required_bytes: int) -> str | None:
    """The free-space refusal for `dest` needing `required_bytes`
    more, or None when the download fits. Phase 3 (B2): the
    preflight_free_space() call every first-run download path
    funnels through. A probe that itself fails (unreadable
    volume) fails OPEN — no refusal on a measurement that never
    happened — and the refusal names need vs free before any
    byte is written."""
    try:
        from ..resilience import resilience_power as _rp
        verdict = _rp.preflight_free_space(
            str(dest.parent), int(required_bytes))
    except Exception:  # noqa: BLE001 — unreadable preflight: open
        return None
    if not isinstance(verdict, dict) or verdict.get("error"):
        return None
    if verdict.get("ok") is True:
        return None
    try:
        free = int(verdict.get("free") or 0)
    except (TypeError, ValueError, OverflowError):
        free = 0
    if isinstance(verdict.get("free"), bool) or free < 0:
        free = 0
    return _rp.preflight_refusal_text(
        str(dest.parent), int(required_bytes), free)


def _clean_label(label) -> str:
    cleaned = "".join(
        " " if ord(c) < 32 or ord(c) == 127 else c
        for c in str(label or "file")
        if not (0x202A <= ord(c) <= 0x202E
                or 0x2066 <= ord(c) <= 0x2069
                or ord(c) in (0x200B, 0x200C, 0x200D, 0xFEFF)))
    text = " ".join(cleaned.split())
    return text[:80] or "file"


def _parse_content_length(value) -> int | None:
    if value is None:
        return 0
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return 0
    if not text.isascii() or not text.isdigit() or len(text) > 18:
        return None
    return int(text)


def _parse_content_range(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.lower().startswith("bytes "):
        return None
    span, sep, total_text = text[6:].strip().partition("/")
    start_text, dash, end_text = span.partition("-")
    if not sep or not dash:
        return None
    start_text, end_text, total_text = (
        start_text.strip(), end_text.strip(), total_text.strip())
    if not (start_text.isascii() and start_text.isdigit()
            and end_text.isascii() and end_text.isdigit()
            and len(start_text) <= 18 and len(end_text) <= 18
            and len(total_text) <= 18):
        return None
    if total_text == "*":
        total = None
    elif total_text.isascii() and total_text.isdigit():
        total = int(total_text)
    else:
        return None
    start, end = int(start_text), int(end_text)
    if end < start or (total is not None and end >= total):
        return None
    return start, end, total


def _usable_download_url(url) -> bool:
    if not isinstance(url, str) or not url or len(url) > 8192:
        return False
    if any(ord(c) <= 32 or ord(c) == 127 for c in url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme.lower() not in ("http", "https"):
            return False
        if not parts.hostname:
            return False
        _port = parts.port
    except Exception:  # noqa: BLE001 — a garbled address is unusable
        return False
    return True


_ACTIVE_DOWNLOADS = {}
_ACTIVE_DOWNLOADS_GUARD = threading.Lock()


def _safe_progress(progress_cb):
    if not callable(progress_cb):
        return lambda _line: None

    def emit(line):
        try:
            progress_cb(line)
        except Exception:
            pass

    return emit


def download_file(url: str, dest: Path, progress_cb: Callable[[str], None],
                  label: str,
                  cancel_event: threading.Event | None = None,
                  progress_asset: str | None = None) -> str | None:
    label = _clean_label(label)
    if not _usable_download_url(url):
        return f"The {label} download address is not usable."
    if not isinstance(dest, (str, os.PathLike)) or not str(dest):
        return f"The {label} download destination is not usable."
    dest = Path(dest)
    progress_cb = _safe_progress(progress_cb)
    key = os.path.normcase(os.path.abspath(str(dest)))
    with _ACTIVE_DOWNLOADS_GUARD:
        lock = _ACTIVE_DOWNLOADS.get(key)
        if lock is None:
            lock = threading.Lock()
            _ACTIVE_DOWNLOADS[key] = lock
    if not lock.acquire(blocking=False):
        return (f"the {label} download is already in progress; "
                "wait for it to finish")
    try:
        return _download_file_inner(url, dest, progress_cb, label,
                                    cancel_event, progress_asset)
    finally:
        lock.release()


def _download_file_inner(url: str, dest: Path,
                         progress_cb: Callable[[str], None],
                         label: str,
                         cancel_event: threading.Event | None = None,
                         progress_asset: str | None = None) -> str | None:
    """Streams `url` to `dest`, reporting progress lines to progress_cb.

    Returns None on success, the sentinel string "CANCELLED" when
    `cancel_event` is set mid-download, or an error string on failure —
    this function never raises. The download lands in a sibling
    ".part" file first and is moved into place with os.replace only
    when complete, so a killed download never leaves a half-file that
    *_ready() would accept (the floors above are the second line of
    defence).

    `progress_asset` (v3.2) names this download in the structured
    progress tracker ("kokoro_model" / "kokoro_voices" / "brain") so
    pack_progress() can report real byte counts next to the text
    lines; the lines themselves are unchanged.

    RESUME (v2.0): if the .part already holds N > 0 bytes, the request
    carries `Range: bytes=N-`. A 206 reply appends to the .part and
    progress counts the resumed bytes (percentages are of the FULL
    file; progress lines start with "Resuming"). A 200 reply means
    the server ignored the range — the .part is truncated and the file
    restarts (a progress line says so). A network failure or a cancel
    KEEPS the .part: it is resume state, not junk (ARCHITECTURE.md
    landmine 13). On success the final size is verified against the
    expected total when the server provided one.

    TRANSPORT (v3.3): the attempt goes through the system proxy when
    one is configured and usable (a single "Downloading via proxy
    host:port" line is emitted — host only, never credentials), and a
    failed huggingface.co attempt is retried ONCE against
    hf-mirror.com — same path, same ".part" resume state; when the
    mirror also fails, the ORIGINAL error is the one returned.

    INTEGRITY (v4.2; extended v5.47, programme item 17): when the
    destination is a pinned file — a tier brain file (MODEL_TIERS)
    or a DOWNLOAD_SHA256 asset (Kokoro, Vosk wake zip, Piper) — the
    completed download is SHA-256-verified against its pin before
    it is promoted into place (see the gate in _download_once). A
    mismatch is an integrity failure, not
    a transport failure: it is returned immediately (no mirror
    retry), the corrupt file is deleted, and the run fails through
    the usual error plumbing.
    """
    from . import local_assets as _la  # INTENTIONAL: facade-at-call-time for batch-3 progress names
    label = _clean_label(label)
    progress_cb = _safe_progress(progress_cb)
    # Gate C (P2-2): the power/network policy, enforced at this
    # download entry point — every asset download in the tree
    # funnels through here (ensure_* paths and the toolbox
    # embedding provisioner), so one gate covers them all. A
    # paused download returns its refusal as the usual error
    # string before any socket opens; callers already surface
    # that string as an ERROR line. Same non-inventions as
    # updater._policy_refusal: no battery-based refusal exists
    # in the policy, and an unreadable policy fails open.
    try:
        from .. import power_policy as _power_policy  # Phase 3 V2: power_policy stays flat
        _policy = _power_policy.current_policy()
        if not _power_policy.downloads_allowed(_policy):
            try:
                _detail = str(_policy.get("reason") or "")
            except Exception:  # noqa: BLE001 — cosmetic
                _detail = ""
            if _detail:
                return f"downloads paused by power/network policy ({_detail})"
            return "downloads paused by power/network policy"
    except Exception:  # noqa: BLE001 — unreadable policy: open
        pass
    # Phase 3 (B2) preflight, before any socket opens: a brain
    # tier's size is known up front (see _known_download_bytes),
    # so a nearly-full disk refuses here with need vs free instead
    # of failing mid-write. The header-based check in
    # _download_once is the second gate (real total, resume-aware)
    # for every asset, including ones with no known size.
    _known = _known_download_bytes(dest)
    if _known is not None:
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except Exception:  # noqa: BLE001 — _download_once mkdirs too
            pass
        _part = dest.with_suffix(dest.suffix + ".part")
        _need = _known - _size(_part)
        if _need > 0:
            _refusal = _preflight_refusal(dest, _need)
            if _refusal is not None:
                if progress_asset:
                    _la._progress_update(progress_asset, state="error",
                                         error=_refusal)
                return _refusal
    opener, proxy_desc = _build_opener(url)
    if proxy_desc:
        try:
            progress_cb(f"Downloading via proxy {proxy_desc}")
        except Exception:
            pass
    result = _download_once(url, dest, progress_cb, label,
                            cancel_event, progress_asset, opener)
    integrity = _integrity_error(result)
    if integrity is not None:
        return integrity
    if result is None:
        from .. import record_family as _rf

        _rf.record_egress_quiet(
            "model-host", "download-request",
            purpose="to download a local model or voice pack",
            bytes_band=">100KB")
        return result
    if result == "CANCELLED":
        return result
    mirror = _mirror_variant(url)
    if mirror is None:
        return result
    try:
        progress_cb(
            f"{label}: huggingface.co didn't answer — "
            "retrying via the hf-mirror.com mirror…"
        )
    except Exception:
        pass
    mirror_opener, _mirror_desc = _build_opener(mirror)
    retry = _download_once(mirror, dest, progress_cb, label,
                           cancel_event, progress_asset, mirror_opener)
    integrity = _integrity_error(retry)
    if integrity is not None:
        return integrity
    if retry is None:
        from .. import record_family as _rf

        _rf.record_egress_quiet(
            "model-host", "download-request",
            purpose="to download a local model or voice pack",
            bytes_band=">100KB")
        return retry
    if retry == "CANCELLED":
        return retry
    if progress_asset:
        # Both hosts failed: the error this function surfaces is the
        # ORIGINAL host's — make the tracker tell the same story, so
        # pack_progress()'s stage error matches the emitted ERROR line
        # instead of the mirror's secondary refusal.
        _la._progress_update(progress_asset, state="error", error=result)  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
    return result


def _download_once(url: str, dest: Path, progress_cb: Callable[[str], None],
                   label: str,
                   cancel_event: threading.Event | None = None,
                   progress_asset: str | None = None,
                   opener=None,
                   _range_retried: bool = False) -> str | None:
    """One attempt at `url` (see download_file for the full contract).
    `opener` carries the system-proxy routing chosen by
    download_file() for the whole call; a missing opener is built
    here so direct callers get the same routing.

    416 RECOVERY (v5.17): when a RESUME attempt (a .part with bytes
    already in it) dies with HTTP 416, the .part is deleted and this
    same URL is retried ONCE, fresh, inside this call — recovery
    happens here, before download_file ever needs its mirror
    fallback. `_range_retried` latches the single retry."""
    from . import local_assets as _la  # INTENTIONAL: facade-at-call-time for batch-3 progress names
    label = _clean_label(label)
    progress_cb = _safe_progress(progress_cb)
    if not _usable_download_url(url):
        return f"The {label} download address is not usable."
    if opener is None:
        opener, _desc = _build_opener(url)
    part = dest.with_suffix(dest.suffix + ".part")

    def cancelled() -> bool:
        try:
            return cancel_event is not None \
                and cancel_event.is_set() is True
        except Exception:
            return False

    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if cancelled():
            return "CANCELLED"
        try:
            part_stat = part.lstat()
        except FileNotFoundError:
            part_stat = None
        if part_stat is not None:
            import stat as _stat

            if part.is_symlink() or not _stat.S_ISREG(part_stat.st_mode):
                err_text = (
                    f"The {label} download could not start because "
                    "its saved partial file is not a regular file. "
                    "Remove it and download again.")
                if progress_asset:
                    _la._progress_update(
                        progress_asset, done=0, state="error",
                        error=err_text)
                return _INTEGRITY_PREFIX + err_text
        existing = _size(part)
        headers = {"User-Agent": "VYUK/local-assets"}
        if existing > 0:
            headers["Range"] = f"bytes={existing}-"
        req = urllib.request.Request(url, headers=headers)
        final_url = url
        with _open_response(req, opener, _DOWNLOAD_TIMEOUT_S) as resp:
            geturl = getattr(resp, "geturl", None)
            if callable(geturl):
                try:
                    final_url = str(geturl() or url)
                except Exception:
                    final_url = url
            status = getattr(resp, "status", 200)
            if isinstance(status, bool) or not isinstance(status, int) \
                    or status not in (200, 206):
                return (f"The {label} download did not finish. "
                        "The server sent an unexpected reply.")
            length = resp.headers.get("Content-Length") \
                if resp.headers else None
            length_val = _parse_content_length(length)
            if length_val is None:
                return (f"The {label} download did not finish. "
                        "The server sent an unreadable size.")
            parsed_range = None
            if status == 206:
                parsed_range = _parse_content_range(
                    resp.headers.get("Content-Range")
                    if resp.headers else None)
                if parsed_range is None:
                    if existing > 0 and not _range_retried:
                        try:
                            part.unlink()
                        except OSError:
                            pass
                        progress_cb(
                            f"{label}: the saved partial download "
                            "can't be resumed - starting this file "
                            "fresh.")
                        return _download_once(
                            url, dest, progress_cb, label,
                            cancel_event, progress_asset, opener,
                            _range_retried=True)
                    return (f"The {label} download did not finish. "
                            "The server sent an unreadable resume "
                            "range.")
                range_start, range_end, range_total = parsed_range
                segment = range_end - range_start + 1
                if range_total is None or range_end + 1 != range_total \
                        or (length_val and length_val != segment):
                    return (f"The {label} download did not finish. "
                            "The server sent only part of the file.")
                length_val = segment

            if status == 206:
                range_start = parsed_range[0]
                if range_start != existing:
                    if not _range_retried:
                        try:
                            part.unlink()
                        except OSError:
                            pass
                        progress_cb(
                            f"{label}: the saved partial download "
                            "can't be resumed - starting this file "
                            "fresh.")
                        return _download_once(
                            url, dest, progress_cb, label,
                            cancel_event, progress_asset, opener,
                            _range_retried=True)
                    return (f"The {label} download did not finish. "
                            "The server resumed from the wrong place.")
                # Resume accepted: append; the expected total is what
                # we already have plus what this response will send.
                downloaded = existing
                total = existing + length_val if length_val else 0
                prefix = "Resuming" if existing else "Downloading"
                mode = "ab" if existing else "wb"
                if total > 0:
                    progress_cb(f"Resuming {label} — {int(downloaded * 100 / total)}%")
                else:
                    progress_cb(f"Resuming {label} — {_human_size(downloaded)} so far")
            else:
                if existing > 0:
                    # The server ignored the Range request (or answered
                    # a fresh 200): truncate and restart this file.
                    progress_cb("Server doesn't support resume — restarting this file.")
                downloaded = 0
                total = length_val
                prefix = "Downloading"
                mode = "wb"

            _known_cap = _known_download_bytes(dest)
            if total > 0 and _known_cap and total > (
                    int(_known_cap * 1.25) + 1024 * 1024):
                err_text = (
                    f"The {label} download arrived larger "
                    "than expected, so the bad file was "
                    "removed. Download it again.")
                if progress_asset:
                    _la._progress_update(
                        progress_asset, done=downloaded,
                        state="error", error=err_text)
                try:
                    part.unlink()
                except OSError:
                    pass
                return _INTEGRITY_PREFIX + err_text
            if progress_asset:
                # The response headers are open: the total (when the
                # server declared one) and the resumed byte count are
                # the structured truth behind the text lines.
                _la._progress_begin(progress_asset,  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
                                total=total if total > 0 else None,
                                done=downloaded)
            # Phase 3 (B2) preflight, before the .part is opened
            # for writing — no byte lands when the disk cannot hold
            # the rest of this file. The need is the remaining
            # bytes (total minus what the .part already holds on a
            # resume); when the server declared no total, a known
            # tier size stands in, and when neither exists there is
            # no refusal — never one on an invented number.
            if total > 0:
                _need = total - downloaded
            else:
                _known_total = _known_download_bytes(dest)
                _need = (_known_total - downloaded
                         if _known_total is not None else 0)
            if _need > 0:
                _refusal = _preflight_refusal(dest, _need)
                if _refusal is not None:
                    if progress_asset:
                        _la._progress_update(progress_asset, done=downloaded,  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
                                         state="error", error=_refusal)
                    return _refusal
            tracked = downloaded
            if total > 0:
                last_pct = int(downloaded * 100 / total)
            else:
                last_pct = -2
            last_mb_step = downloaded // (10 * 1024 * 1024)
            first_chunk = mode == "wb"
            content_type = resp.headers.get("Content-Type", "") \
                if getattr(resp, "headers", None) else ""
            pending = None
            if first_chunk and not cancelled():
                pending = resp.read(_CHUNK_BYTES)
                if pending:
                    from ..senses_wifi import (
                        captive_portal_line, looks_like_captive_portal)

                    if looks_like_captive_portal(
                            pending, content_type) or pending.lstrip(
                                b" \xef\xbb\xbf\r\n\t").lower().startswith(
                                    (b"<!doctype html", b"<html")):
                        err_text = captive_portal_line(
                            f"The {label} download")
                        if progress_asset:
                            _la._progress_update(
                                progress_asset, done=downloaded,
                                state="error", error=err_text)
                        return _INTEGRITY_PREFIX + err_text
            if pending is None and cancelled():
                if progress_asset:
                    _la._progress_update(progress_asset, done=downloaded,
                                         state="paused")
                return "CANCELLED"
            known_cap = _known_download_bytes(dest)
            hard_cap = total if total > 0 else (
                int(known_cap * 1.25) + 1024 * 1024
                if known_cap else 0)
            with open(part, mode) as out:
                while True:
                    if pending is not None:
                        chunk = pending
                        pending = None
                    elif cancelled():
                        if progress_asset:
                            _la._progress_update(progress_asset, done=downloaded,  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
                                             state="paused")
                        return "CANCELLED"
                    else:
                        chunk = resp.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if hard_cap and downloaded > hard_cap:
                        err_text = (
                            f"The {label} download arrived larger "
                            "than expected, so the bad file was "
                            "removed. Download it again.")
                        if progress_asset:
                            _la._progress_update(
                                progress_asset, done=downloaded,
                                state="error", error=err_text)
                        out.close()
                        try:
                            part.unlink()
                        except OSError:
                            pass
                        return _INTEGRITY_PREFIX + err_text
                    if progress_asset and (
                        downloaded - tracked >= 262144 or downloaded >= total
                    ):
                        _la._progress_update(progress_asset, done=downloaded)  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
                        tracked = downloaded
                    if cancelled():
                        if progress_asset:
                            _la._progress_update(progress_asset, done=downloaded,  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
                                             state="paused")
                        return "CANCELLED"
                    if total > 0:
                        pct = min(100, int(downloaded * 100 / total))
                        if pct - last_pct >= 2 or downloaded >= total:
                            progress_cb(f"{prefix} {label} — {pct}%")
                            last_pct = pct
                    else:
                        mb_step = downloaded // (10 * 1024 * 1024)
                        if mb_step > last_mb_step:
                            progress_cb(
                                f"{prefix} {label} — "
                                f"{downloaded / (1024 * 1024):.0f} MB"
                            )
                            last_mb_step = mb_step
        if cancelled():
            if progress_asset:
                _la._progress_update(progress_asset, done=downloaded, state="paused")  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
            return "CANCELLED"
        if total > 0 and downloaded > total:
            try:
                part.unlink()
            except OSError:
                pass
            err_text = (f"The {label} download arrived larger "
                        "than expected, so the bad file was "
                        "removed. Download it again.")
            if progress_asset:
                _la._progress_update(progress_asset, done=downloaded,
                                 state="error", error=err_text)
            return _INTEGRITY_PREFIX + err_text
        if total > 0 and downloaded != total:
            err_text = (f"The {label} download stopped before "
                        "it finished. It will resume next "
                        "time.")
            if progress_asset:
                _la._progress_update(progress_asset, done=downloaded,  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
                                 state="error", error=err_text)
            return err_text
        if downloaded == 0:
            try:
                part.unlink()
            except OSError:
                pass
            err_text = (f"The {label} download arrived empty, so "
                        "nothing was saved. Download it again.")
            if progress_asset:
                _la._progress_update(progress_asset, done=0,
                                 state="error", error=err_text)
            return _INTEGRITY_PREFIX + err_text
        if total <= 0:
            known_total = _exact_download_bytes(dest)
            if known_total is not None and downloaded != known_total:
                if downloaded > known_total:
                    try:
                        part.unlink()
                    except OSError:
                        pass
                    err_text = (f"The {label} download arrived "
                                "damaged, so the bad file was "
                                "removed. Download it again.")
                    if progress_asset:
                        _la._progress_update(
                            progress_asset, done=downloaded,
                            state="error", error=err_text)
                    return _INTEGRITY_PREFIX + err_text
                err_text = (f"The {label} download stopped before "
                            "it finished. It will resume next "
                            "time.")
                if progress_asset:
                    _la._progress_update(
                        progress_asset, done=downloaded,
                        state="error", error=err_text)
                return err_text
        # v4.2 INTEGRITY GATE (extended v5.47, programme item 17):
        # a PINNED file — a tier brain file (MODEL_TIERS) or one of
        # the DOWNLOAD_SHA256 assets (Kokoro pair, Vosk wake zip,
        # Piper voice + config) — is verified against its SHA-256
        # while it is still the .part: the file only counts as ready
        # once os.replace promotes it, and a corrupt file never gets
        # promoted. On a mismatch the .part is DELETED, not kept: its
        # bytes are wrong, so resuming them could never heal the file
        # (this is the one deliberate exception to landmine 13's
        # "keep the .part" rule, which exists for INCOMPLETE
        # downloads). The failure returns sentinel-marked so
        # download_file skips its mirror retry and the error flows
        # through the normal plumbing (stage error, persisted
        # last_error, run state "failed", 600 s auto-retry cadence).
        # Files with no hash on record (a custom brain) skip the
        # gate entirely. Files already on disk are deliberately NOT
        # re-hashed at startup — verification is a
        # download-completion gate, not a multi-GB read tax on every
        # launch.
        expected_sha = _tier_sha256(dest)
        if expected_sha is not None and sha256_of(part) != expected_sha:
            try:
                part.unlink()
            except OSError:
                pass
            err_text = (
                f"The {label} download arrived damaged, so "
                "the bad file was removed. Download it again."
            )
            if progress_asset:
                _la._progress_update(progress_asset, done=downloaded,  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
                                 state="error", error=err_text)
            return _INTEGRITY_PREFIX + err_text
        if total <= 0:
            progress_cb(f"{prefix} {label} — {_human_size(downloaded)}")
        if progress_asset:
            _la._progress_update(progress_asset, done=downloaded,  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
                             total=total if total > 0 else downloaded,
                             state="done")
        os.replace(part, dest)
        if progress_asset:
            # Record which host actually served the file — the
            # doctor quotes it, and it is how a mirror save becomes
            # visible instead of silent.
            host = urllib.parse.urlsplit(final_url).hostname
            if host:
                _la._progress_update(progress_asset, via=host)  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
                _la._record_served_by(host)  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
        return None
    except Exception as e:  # noqa: BLE001 — callers want a string, not a raise
        # 416 RECOVERY (v5.17): a resume refused with "416 Range Not
        # Satisfiable" can NEVER succeed — the saved .part is already
        # complete, or oversized/poisoned (e.g. written while an old
        # broken URL served different bytes), so every future Range
        # request fails the same way and the download is stuck
        # forever. Delete the .part and retry this URL once, fresh,
        # inside this call; the retry's outcome is the call's
        # outcome. A 416 on a fresh attempt (nothing saved) stays a
        # plain error, and _range_retried caps this at two attempts.
        if (not _range_retried
                and isinstance(e, urllib.error.HTTPError)
                and getattr(e, "code", None) == 416
                and (locals().get("existing", 0) or 0) > 0):
            try:
                part.unlink()
            except OSError:
                pass
            progress_cb(
                f"{label}: the saved partial download can't be "
                "resumed — starting this file fresh.")
            return _download_once(url, dest, progress_cb, label,
                                  cancel_event, progress_asset, opener,
                                  _range_retried=True)
        # The .part (if any bytes landed) is deliberately KEPT: it is
        # the resume state the next attempt continues from.
        err_text = (f"The {label} download did not finish. "
                        + plain_error_text(e))
        if progress_asset:
            if cancelled():
                _la._progress_update(  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
                    progress_asset,
                    done=locals().get("downloaded", 0) or 0,
                    state="paused",
                )
            else:
                _la._progress_update(  # INTENTIONAL: facade-at-call-time (batch 3 owns progress)
                    progress_asset,
                    done=locals().get("downloaded", 0) or 0,
                    state="error",
                    error=err_text,
                )
        return err_text
