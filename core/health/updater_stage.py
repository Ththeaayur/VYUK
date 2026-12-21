"""Download + stage — split from updater.py (B24)."""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from ..resilience.resilience_power import preflight_free_space
from .. import store_base
from ..version import VERSION, canonical_version, parse_version, version_newer
from .updater_paths import _DOWNLOAD_TIMEOUT_S, _RUN_LOCK, _MARKER_NAME, _flatten_text, _frozen_windows, _log, _manual_install_result, _now_iso, _package_root, _sha256_of, _staging_dir  # INTENTIONAL: shared helpers/constants
from .updater_policy import _policy_refusal, metered_state  # INTENTIONAL: shared helper
from .updater_protect import _is_protected_rel  # INTENTIONAL: shared helper
from .updater_transport import _opener_for, _transport_error  # INTENTIONAL: shared helpers


# ---------------------------------------------------------------------------
# Updates Phase 3 — download hardening (U-06 disk preflight, U-12
# progress / pause / cancel, U-11 metered-unknown gate).
# ---------------------------------------------------------------------------

_UNKNOWN_SIZE_FLOOR_BYTES = 128 * 1024 * 1024
"""Free-space floor when the zip's size is unknown (the server
sent no Content-Length): refuse only when free space is below
the .part already on disk + this floor. 128 MiB covers a whole
real stage (measured app-code zip ~24-28 MB + extracted tree
~66 MB, Phase 0 §d — ~100 MB together) with margin, so it
refuses only a disk that genuinely cannot stage any real
update — never a download that could fit."""

_EXTRACTION_ALLOWANCE_X = 2
"""Extraction headroom as a multiple of the zip size, for the
exact-size preflight: the staged tree is roughly the zip again
once extracted (measured source tree 66 MB vs 28 MB zip is
~2.4x; frozen .pyc payloads compress worse, so 2x is the
conservative end). The exact preflight requires
remaining-bytes + this allowance free."""

_MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024 * 1024
"""Hard cap on one update download. The app-code zip is tens of
MB and even a frozen bundle is ~1 GB; a stream past 4 GiB is a
broken or hostile server, not an update, and must not fill the
disk. Refused by name, .part deleted (bytes past the cap can
never become a valid update)."""

_MAX_EXTRACTED_BYTES = 2 * 1024 * 1024 * 1024
_MAX_EXTRACTED_FILES = 20000
_PROGRESS_LOG_MIN_INTERVAL_S = 1.0
_PROGRESS_LOG_MIN_PCT = 5.0
_PROGRESS_CALLBACK_MIN_INTERVAL_S = 0.25
"""Progress logging / callback throttle: at most one log line
per second or per 5%, at most one callback per 0.25 s while
downloading (state changes always fire at once)."""


def _human_bytes(n) -> str:
    """Plain-words byte count for refusal messages, e.g. 1536 ->
    "1.5 KB", 28 MiB -> "28 MB", 1.2 GiB -> "1.2 GB". Never
    raises."""
    try:
        value = float(int(n))
    except (TypeError, ValueError):
        return "unknown"
    if value < 0:
        value = 0.0
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "bytes":
                return f"{int(value)} bytes"
            text = f"{value:.1f}"
            if text.endswith(".0"):
                text = text[:-2]
            return f"{text} {unit}"
        value /= 1024
    return f"{int(value)} bytes"


def _disk_preflight(dest: Path, version: str | None,
                    expected_total: int | None) -> str | None:
    """U-06: free-space preflight for one download. `dest` is the
    zip's final path (its sibling .part is what already exists);
    `expected_total` is the zip's full size when the server
    provided a Content-Length, else None (unknown size — the
    floor rule). Returns a plain-words refusal naming need vs
    free, or None when the download may proceed. Never raises;
    an unreadable free-space reading fails OPEN (the old
    behaviour) — a real ENOSPC still surfaces as a download
    error rather than a false refusal.

    The free-space read goes through resilience_power's
    preflight_free_space() (its first caller in the tree), whose
    disk_free_bytes() is a module attribute — suites stub it
    there (mock.patch.object on
    core.resilience.resilience_power.disk_free_bytes), the
    repo's monkeypatch seam convention."""
    part = dest.with_suffix(dest.suffix + ".part")
    try:
        have = part.stat().st_size if part.exists() else 0
    except OSError:
        have = 0
    if expected_total is None:
        required = have + _UNKNOWN_SIZE_FLOOR_BYTES
    else:
        remaining = max(0, int(expected_total) - have)
        required = remaining + _EXTRACTION_ALLOWANCE_X * int(
            expected_total)
    try:
        verdict = preflight_free_space(str(dest.parent), required)
    except Exception:  # noqa: BLE001 — preflight answers, never crashes
        return None
    if not isinstance(verdict, dict):
        return None
    if verdict.get("error"):
        _log(f"update {version}: disk preflight unreadable "
             f"({verdict.get('error')}) — proceeding")
        return None
    if verdict.get("ok"):
        return None
    free = verdict.get("free", 0)
    try:
        free = int(free)
    except (TypeError, ValueError):
        free = 0
    label = f"VYUK {version}" if version else "the update"
    return (f"not enough free disk space to download {label} — "
            f"you need {_human_bytes(required)} free, "
            f"you have {_human_bytes(free)}")


# ---------------------------------------------------------------------------
# Download progress / pause / cancel (U-12).
#
# One module-level snapshot, guarded by a lock, so the GUI and
# voice paths can read it from any thread at any time without
# guessing this module's design. The snapshot keeps its LAST
# terminal state ("done" / "cancelled" / "error") until the next
# download starts — "idle" means no download has ever run in
# this process. "downloading" / "paused" are the active states.
# pause/resume/cancel only ever affect the ACTIVE download: the
# flags are reset at the start of each download, so a stale
# pause or cancel can never poison a later one, and calling them
# with no download active is a harmless no-op.
# ---------------------------------------------------------------------------

_UNSET = object()

_progress_lock = threading.Lock()
_progress = {"state": "idle", "downloaded": 0, "total": None,
             "version": None, "started_at": None}
_pause_event = threading.Event()
_cancel_event = threading.Event()


def download_progress() -> dict:
    """The live download snapshot: {"state", "downloaded",
    "total", "started_at", "version"} — "downloaded" is bytes
    already on disk (including a resumed .part), "total" is the
    zip's full size or None when the server did not say.
    Thread-safe; returns a copy. "idle" when no download has
    ever run in this process."""
    with _progress_lock:
        return dict(_progress)


def _set_progress(*, state=_UNSET, downloaded=_UNSET, total=_UNSET,
                  version=_UNSET, started_at=_UNSET):
    with _progress_lock:
        if state is not _UNSET:
            _progress["state"] = state
        if downloaded is not _UNSET:
            _progress["downloaded"] = int(downloaded)
        if total is not _UNSET:
            _progress["total"] = (None if total is None
                                  else int(total))
        if version is not _UNSET:
            _progress["version"] = version
        if started_at is not _UNSET:
            _progress["started_at"] = started_at


def pause_download() -> dict:
    """Pause the active download (if any): the read loop
    suspends between chunks and keeps the .part for resume. A
    paused download is NOT a failure — the snapshot reads
    "paused" once the loop suspends (within one chunk read; the
    in-flight chunk still lands) and the download continues on
    resume_download(). Returns {"ok": True, "state": <snapshot
    state>} — the state at call time is still "downloading"
    until the loop suspends, which is the honest report: the
    loop, not the request, is the authority on what it is
    doing."""
    _pause_event.set()
    return {"ok": True, "state": download_progress()["state"]}


def resume_download() -> dict:
    """Resume a paused download. Returns {"ok": True, "state":
    <snapshot state>}."""
    _pause_event.clear()
    if download_progress()["state"] == "paused":
        _set_progress(state="downloading")
    return {"ok": True, "state": download_progress()["state"]}


def cancel_download() -> dict:
    """Cancel the active download (if any): the read loop stops
    promptly, within one chunk read. CANCEL KEEPS THE .part
    (the plan's default, recorded here): the next
    download_and_stage() resumes from it via Range, so a
    cancelled download costs nothing but time. A cancelled
    download is reported as state "cancelled", never "error"
    and never "staged", and no staged marker is written.
    Cancelling also wakes a paused loop so the cancel is seen
    at once. The snapshot flips to "cancelled" once the loop
    stops (within one chunk read) — the loop, not the request,
    is the authority on what it is doing. Returns {"ok": True,
    "state": <snapshot state>}."""
    _cancel_event.set()
    _pause_event.clear()  # wake a paused loop so it sees the cancel
    return {"ok": True, "state": download_progress()["state"]}


# ---------------------------------------------------------------------------
# download_and_stage()
# ---------------------------------------------------------------------------


def _content_range(header):
    if not isinstance(header, str):
        return None
    text = header.strip().lower()
    if not text.startswith("bytes "):
        return None
    span, sep, total = text[6:].partition("/")
    start, dash, end = span.partition("-")
    if not sep or not dash:
        return None
    start = start.strip()
    end = end.strip()
    total = total.strip()
    if not start.isdigit() or not end.isdigit():
        return None
    if total != "*" and not total.isdigit():
        return None
    return (int(start), int(end),
            None if total == "*" else int(total))


def _content_range_start(header) -> int | None:
    """The start offset of a Content-Range header
    ("bytes 100-199/200"), or None when absent/unparseable."""
    if not isinstance(header, str):
        return None
    text = header.strip().lower()
    if not text.startswith("bytes "):
        return None
    start = text[6:].split("-", 1)[0].strip()
    return int(start) if start.isdigit() else None


def _download_resumable(url: str, dest: Path, on_progress=None,
                        version: str | None = None) -> str | None:
    """Streams `url` to `dest` via a sibling ".part" file, following
    local_assets' resume discipline. Returns None on success (dest
    promoted into place), the literal "cancelled" when
    cancel_download() stopped it (the .part is KEPT for resume),
    or an error string; transport failures KEEP the .part so the
    next attempt resumes.

    Progress (U-12): `on_progress(downloaded, total_or_None,
    state)` is called on every state change and at most every
    0.25 s while downloading, with monotonic byte counts ending
    at the full size ("done"); the module-level snapshot
    (download_progress()) is updated on every chunk. A slow or
    trickling server is fine: the 30 s socket timeout is per
    read() call, and nothing here resets a per-chunk budget —
    a chunk an hour apart still completes. Progress logging is
    throttled (one line per second or per 5%), never per chunk.

    Pause: the loop suspends between chunks while the pause flag
    is set, keeping the .part and the open response. A very long
    pause may still outlive the socket (the next read can time
    out) — that attempt then fails with the .part kept, and the
    next download_and_stage() resumes it; pause is best-effort
    within one attempt, resume is the backstop.

    The exact-size disk preflight (U-06) runs here, from the
    response's own Content-Length, BEFORE the .part is opened —
    no body byte is written when it refuses."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    # A stale pause/cancel from an earlier download must never
    # poison this one: the flags belong to the ACTIVE download.
    _cancel_event.clear()
    _pause_event.clear()
    _set_progress(state="downloading", downloaded=0, total=None,
                  version=version, started_at=_now_iso())
    downloaded = 0
    total = None
    last_callback_at = time.monotonic()
    last_callback_state = None
    last_log_at = time.monotonic()
    last_log_pct = 0.0

    def _emit(state, *, force=False):
        nonlocal last_callback_at, last_callback_state
        nonlocal last_log_at, last_log_pct
        now = time.monotonic()
        if on_progress is not None:
            state_changed = state != last_callback_state
            due = (now - last_callback_at
                   >= _PROGRESS_CALLBACK_MIN_INTERVAL_S)
            if force or state_changed or (
                    state == "downloading" and due):
                try:
                    on_progress(downloaded, total, state)
                except Exception:  # noqa: BLE001 — a callback must never break the download
                    pass
                last_callback_at = now
                last_callback_state = state
        # Throttled progress logging, downloading only: at most
        # one line per second or per 5% — never per chunk.
        # Terminal states are logged once by _download_and_stage.
        if state == "downloading" and total:
            pct = 100.0 * downloaded / total
            if (now - last_log_at >= _PROGRESS_LOG_MIN_INTERVAL_S
                    or pct - last_log_pct >= _PROGRESS_LOG_MIN_PCT):
                _log(f"update {version}: downloading "
                     f"{downloaded}/{total} bytes ({pct:.0f}%)")
                last_log_at = now
                last_log_pct = pct

    for attempt in (0, 1):
        if part.is_symlink():
            part.unlink()
        have = part.stat().st_size if part.exists() else 0
        downloaded = have
        headers = {"User-Agent": f"VYUK-Updater/{VERSION}"}
        if have > 0:
            headers["Range"] = f"bytes={have}-"
        request = urllib.request.Request(url, headers=headers)
        try:
            with _opener_for(url).open(
                    request, timeout=_DOWNLOAD_TIMEOUT_S) as resp:
                status = getattr(resp, "status", 200)
                if status not in (200, 206):
                    _set_progress(state="error")
                    _emit("error", force=True)
                    return (f"download failed: the server "
                            f"answered HTTP {status!r} instead "
                            f"of the update file")
                range_total = None
                if status == 206:
                    parsed_range = _content_range(
                        resp.headers.get("Content-Range"))
                    length_head = resp.headers.get(
                        "Content-Length")
                    length_ok = True
                    if length_head is not None:
                        try:
                            length_ok = int(length_head) == (
                                parsed_range[1]
                                - parsed_range[0] + 1) \
                                if parsed_range else False
                        except (TypeError, ValueError):
                            length_ok = False
                    if parsed_range is None or \
                            parsed_range[0] != have or \
                            parsed_range[1] < parsed_range[0] or \
                            (parsed_range[2] is not None and
                             parsed_range[2]
                             <= parsed_range[1]) or \
                            not length_ok:
                        if attempt == 0 and part.exists() \
                                and have > 0:
                            part.unlink()
                            continue
                        _set_progress(state="error")
                        _emit("error", force=True)
                        return ("download failed: the server "
                                "resumed from the wrong place")
                    range_total = parsed_range[2]
                if have > 0 and status == 200:
                    have = 0  # server ignored the range: restart
                    downloaded = 0
                mode = "ab" if (have > 0 and status == 206) else "wb"
                length = resp.headers.get("Content-Length")
                expected = None
                if length is not None:
                    try:
                        parsed_length = int(length)
                    except ValueError:
                        parsed_length = -1
                    if parsed_length >= 0:
                        expected = have + parsed_length \
                            if mode == "ab" else parsed_length
                if range_total is not None:
                    expected = range_total
                if expected is not None and \
                        expected > _MAX_DOWNLOAD_BYTES:
                    part.unlink(missing_ok=True)
                    _set_progress(state="error")
                    _emit("error", force=True)
                    return ("download refused: the update is "
                            f"{_human_bytes(expected)}, larger than "
                            "any real VYUK update")
                total = expected
                _set_progress(downloaded=downloaded, total=total)
                # U-06 exact-size preflight, from the response's
                # own Content-Length, BEFORE the .part is opened
                # (or written): a refusal here writes no byte.
                if expected is not None:
                    refusal = _disk_preflight(dest, version, expected)
                    if refusal is not None:
                        _set_progress(state="error")
                        _emit("error", force=True)
                        return refusal
                _emit("downloading", force=True)
                with open(part, mode) as fh:
                    while True:
                        # Pause: suspend the loop, keep the .part.
                        # The wait times out so a cancel issued
                        # while paused is still seen promptly.
                        while _pause_event.is_set():
                            _set_progress(state="paused")
                            _emit("paused")
                            if _cancel_event.is_set():
                                break
                            _pause_event.wait(timeout=0.2)
                        if _cancel_event.is_set():
                            _set_progress(state="cancelled")
                            _emit("cancelled", force=True)
                            return "cancelled"
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        if downloaded + len(chunk) > \
                                _MAX_DOWNLOAD_BYTES:
                            fh.close()
                            part.unlink(missing_ok=True)
                            _set_progress(state="error")
                            _emit("error", force=True)
                            return ("download refused: the update "
                                    "grew larger than any real "
                                    "VYUK update")
                        fh.write(chunk)
                        downloaded += len(chunk)
                        _set_progress(downloaded=downloaded)
                        _emit("downloading")
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and attempt == 0 and part.exists():
                part.unlink()  # range unsatisfiable: start fresh once
                continue
            _set_progress(state="error")
            _emit("error", force=True)
            return f"download failed (HTTP {exc.code})"
        except Exception as exc:  # noqa: BLE001
            _set_progress(state="error")
            _emit("error", force=True)
            return f"download failed: {exc}"[:300]
        got = part.stat().st_size if part.exists() else 0
        if expected is not None and got != expected:
            _set_progress(state="error")
            _emit("error", force=True)
            return (f"download incomplete ({got} of {expected} "
                    f"bytes) — the partial file is kept and the "
                    f"next attempt resumes")
        os.replace(part, dest)
        from .. import record_family as _rf

        _rf.record_egress_quiet(
            "update-feed", "download-request",
            purpose="to download the update",
            bytes_band=">100KB")
        _set_progress(state="done", downloaded=got, total=expected)
        _emit("done", force=True)
        return None
    _set_progress(state="error")
    _emit("error", force=True)
    return "download failed"


def _extract_staged(zip_path: Path, version: str) -> dict:
    """Extracts the release zip into the staging tree and builds the
    per-file inventory. Returns {"files": {relpath: sha256}} or
    {"error": message}. Zip-slip guarded; a data/ directory inside
    the zip is never staged (user data is not update payload)."""
    tree = _staging_dir() / version
    if tree.exists():
        shutil.rmtree(tree)
    tree.mkdir(parents=True, exist_ok=True)
    root_name = _package_root().name
    try:
        archive = zipfile.ZipFile(zip_path)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"update download is not a readable zip: {exc}"}
    with archive:
        infos = [i for i in archive.infolist()
                 if i.filename and not i.filename.endswith("/")]
        names = [i.filename for i in infos]
        if len(names) > _MAX_EXTRACTED_FILES:
            return {"error": "update zip contains too many files"}
        if sum(max(0, i.file_size) for i in infos) > \
                _MAX_EXTRACTED_BYTES:
            return {"error": "update zip expands larger than "
                             "any real VYUK update"}
        for info in infos:
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000 or info.flag_bits & 0x1:
                return {"error": "update zip contains a link or "
                                 "encrypted entry: "
                                 f"{info.filename!r}"}
            if "\\" in info.filename:
                return {"error": "update zip contains a "
                                 "backslash path: "
                                 f"{info.filename!r}"}
        lowered = [n.lower() for n in names]
        if len(set(lowered)) != len(lowered):
            return {"error": "update zip contains duplicate "
                             "file entries"}
        # Release zips wrap the tree in a single top folder named
        # after the package (voice_assistant/…); descend into it when
        # present so the staged tree IS the package tree.
        tops = {n.split("/")[0] for n in names}
        prefix = ""
        if len(tops) == 1 and tops.pop() == root_name:
            prefix = root_name + "/"
        # Gate B (P0-3): a payload carrying a credential path is
        # refused WHOLE, before anything is written to staging.
        # (data/ entries are skipped below, as before — user data
        # is never update payload, and skipping it is safe.)
        for name in names:
            rel = name[len(prefix):] if prefix else name
            if rel and _is_protected_rel(rel):
                return {"error": f"update zip contains a protected "
                                 f"credential path: {rel!r} — refusing "
                                 f"the update so your .env and tokens "
                                 f"can never be overwritten by it"}
        inventory: dict[str, str] = {}
        extracted_bytes = 0
        resolved_tree = tree.resolve()
        for name in names:
            rel = name[len(prefix):] if prefix else name
            if not rel or rel.split("/")[0] == "data":
                continue
            target = (tree / rel).resolve()
            if target != resolved_tree and \
                    resolved_tree not in target.parents:
                return {"error": f"update zip escapes its staging "
                                 f"directory: {name!r}"}
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with archive.open(name) as src, \
                        open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
            except Exception as exc:  # noqa: BLE001
                return {"error": f"couldn't extract {name!r}: {exc}"}
            extracted_bytes += target.stat().st_size
            if extracted_bytes > _MAX_EXTRACTED_BYTES:
                return {"error": "update zip expands larger "
                                 "than any real VYUK update"}
            inventory[Path(rel).as_posix()] = _sha256_of(target)
    if not inventory:
        return {"error": "update zip contained no package files"}
    return {"files": inventory}


def download_and_stage(info: dict, *, on_progress=None,
                       allow_on_unknown_metered: bool = False) -> dict:
    """Downloads the update described by a check() "available"
    result, verifies it, and stages it for the next startup's
    apply_staged(). Never touches live files. Never raises.

    States: "staged", "integrity" (sha256 mismatch — the corrupt
    download is deleted, distinctly from a transport failure),
    "cancelled" (cancel_download() stopped it — the .part is
    kept for resume, no staged marker written), "metered_unknown"
    (the connection's metered state is unknown and the caller
    did not acknowledge it — nothing was downloaded), "error"
    (anything else, message included).

    `on_progress(downloaded, total_or_None, state)` is the
    progress callback (U-12); download_progress() is the
    thread-safe snapshot the GUI/voice can poll instead.
    `allow_on_unknown_metered` (U-11): pass True only after the
    user confirmed a download on a connection whose metered
    state could not be determined — the default False refuses
    before any byte, because a ~1 GB download must never start
    silently on a possibly-metered connection.
    """
    try:
        return _download_and_stage(
            info, on_progress=on_progress,
            allow_on_unknown_metered=allow_on_unknown_metered)
    except Exception as exc:  # noqa: BLE001 — report, never raise
        return {"state": "error", "message": f"staging failed: {exc}"[:300]}


def _download_and_stage_impl(info: dict, extract=None,
                        staging_dir=None, on_progress=None,
                        allow_on_unknown_metered: bool = False) -> dict:
    """`extract` / `staging_dir` are the Mac seam (Mac Phase 7,
    Group C): the Mac updater plugs in its own bundle extractor
    and its own staging dir (under the frozen data dir), while
    the download / hash / policy / transport / marker pipeline
    stays exactly this one. Defaults preserve the Windows
    behaviour byte-identically: the tree extractor into
    data/update_staging/. An extractor returns {"files": ...}
    or {"error": ...}; it may also carry "bundle" / "kind",
    which are copied into the marker."""
    if extract is None and _frozen_windows():
        version = info.get("version") if isinstance(info, dict) else None
        result = _manual_install_result(
            canonical_version(version))
        _log("update download refused on frozen Windows: "
             + result["message"])
        return result
    if not isinstance(info, dict):
        return {"state": "error", "message": "no update info to stage"}
    # Gate C (P2-2): the policy gate sits BEFORE any download
    # — a paused download never opens a socket, regardless of
    # whether the update info itself is valid.
    policy_refusal = _policy_refusal("download")
    if policy_refusal is not None:
        return {"state": "error", "message": policy_refusal}
    # U-11 (updates Phase 3), route (ii) — the honest unknown:
    # the gate above refuses only a POSITIVELY detected metered
    # connection, and the detector that would detect it does not
    # exist on real Windows (no winrt binding — Phase 0 A3), so
    # the state there is always "unknown" today. A ctypes/COM
    # detector was NOT shipped: it is unverifiable from this
    # Linux cell and would be an untested claim on the exact path
    # the no-unverified-work rule governs. So an unknown state
    # refuses here, before any socket, unless the caller passes
    # allow_on_unknown_metered=True — which the GUI does only
    # after the user confirms ("couldn't tell if this connection
    # is metered — download anyway?"). check() is deliberately
    # NOT gated this way: it fetches only the ≤256 KiB manifest,
    # and the quiet daily check must keep working — the large
    # download is where the bytes are, and this gate is where
    # they are stopped.
    if allow_on_unknown_metered is not True and \
            metered_state() == "unknown":
        return {"state": "metered_unknown",
                "message": "couldn't tell if this connection is "
                           "metered, so the update hasn't started "
                           "downloading yet — downloading on a "
                           "metered connection can use up your "
                           "data. Download anyway, or wait until "
                           "you're on an unmetered connection.",
                "metered_state": "unknown"}
    version = info.get("version")
    if parse_version(version) is None:
        return {"state": "error",
                "message": f"update info has no usable version "
                           f"({version!r})"[:300]}
    version = canonical_version(version)
    if not version_newer(version, VERSION):
        return {"state": "error",
                "message": f"update {version} is not newer than the "
                           f"running build ({VERSION})"}
    min_version = info.get("min_version")
    if min_version is not None and \
            parse_version(min_version) is None:
        return {"state": "error",
                "message": "update info has an unusable "
                           f"min_version ({min_version!r})"[:300]}
    if min_version is not None:
        min_version = canonical_version(min_version)
    if min_version is not None and \
            version_newer(min_version, VERSION):
        return {"state": "error",
                "message": f"this update needs VYUK {min_version} or "
                           f"newer first (running {VERSION})"}
    raw_url = info.get("url")
    url = raw_url.strip() if isinstance(raw_url, str) else ""
    refusal = _transport_error(url) if url else "update info names no URL"
    if refusal is not None:
        return {"state": "error", "message": refusal}
    raw_sha = info.get("sha256")
    expected_sha = raw_sha.strip().lower() \
        if isinstance(raw_sha, str) else ""
    if len(expected_sha) != 64 or any(
            c not in "0123456789abcdef" for c in expected_sha):
        return {"state": "error",
                "message": "update info has no valid sha256 — "
                           "refusing to download an unverifiable file"}
    # Updates Phase 4 (U-07): never stage — let alone download —
    # a version this install already tried and failed to start,
    # from the same feed state (same version + same zip sha256).
    # check() already refuses to offer it; this is the defence
    # at the stage level for a caller that hands info in
    # directly. A newer version, or the same version with
    # different bytes, stages normally.
    from .updater_records import is_version_bad as _is_bad
    if _is_bad(version, expected_sha):
        _log(f"update {version}: refused — that version failed "
             f"its first-boot check before")
        return {"state": "error",
                "message": f"VYUK {version} was tried on this "
                           f"install and wouldn't start, so it "
                           f"isn't offered again — a newer version "
                           f"will be offered when one is published",
                "version": version}
    download_dir = (staging_dir if staging_dir is not None
                    else _staging_dir()) / "download"
    dest = download_dir / f"nova-update-{version}.zip"
    # U-06 floor preflight — BEFORE the first byte is fetched
    # (and before any socket opens): when the zip's size is
    # unknown, refuse only below the floor. The exact-size check
    # runs inside _download_resumable once the server's
    # Content-Length is known, before any body byte is written.
    download_dir.mkdir(parents=True, exist_ok=True)
    floor_refusal = _disk_preflight(dest, version, None)
    if floor_refusal is not None:
        _log(f"update {version}: {floor_refusal}")
        return {"state": "error", "message": floor_refusal}
    failure = _download_resumable(url, dest, on_progress=on_progress,
                                  version=version)
    if failure == "cancelled":
        # U-12 cancel: KEEP the .part for resume (the plan's
        # default, recorded here and in cancel_download()) — a
        # distinct state, never "error", and no staged marker is
        # written: the marker write below is never reached.
        snap = download_progress()
        _log(f"update {version}: download cancelled at "
             f"{snap['downloaded']} of "
             f"{snap['total'] if snap['total'] is not None else 'unknown'}"
             f" bytes — .part kept for resume")
        return {"state": "cancelled",
                "message": "update download cancelled — the partial "
                           "file is kept so you can resume it later",
                "version": version,
                "downloaded": snap["downloaded"],
                "total": snap["total"]}
    if failure is not None:
        _log(f"update {version}: {failure}")
        return {"state": "error", "message": failure}
    actual_sha = _sha256_of(dest)
    if actual_sha != expected_sha:
        # The v4.2 rule: bytes that failed verification are DELETED,
        # never kept for resume — they can never become valid.
        dest.unlink(missing_ok=True)
        _log(f"update {version}: sha256 mismatch — download deleted")
        return {"state": "integrity",
                "message": "the downloaded update failed its SHA-256 "
                           "integrity check and was deleted; "
                           "nothing was staged"}
    extracted = (extract or _extract_staged)(dest, version)
    if not isinstance(extracted, dict) or \
            ("error" not in extracted and
             not isinstance(extracted.get("files"), dict)):
        return {"state": "error",
                "message": "update extraction gave no usable result"}
    if "error" in extracted:
        _log(f"update {version}: {extracted['error']}")
        return {"state": "error", "message": extracted["error"]}
    files = extracted["files"]
    if not files or len(files) > _MAX_EXTRACTED_FILES:
        return {"state": "error",
                "message": "update extraction gave no usable "
                           "file inventory"}
    for rel, sha in files.items():
        parts = rel.split("/") if isinstance(rel, str) else []
        if not isinstance(rel, str) or not rel or \
                "\\" in rel or rel.startswith("/") or \
                any(part in ("", ".", "..") for part in parts) or \
                parts[0].lower() == "data" or \
                _is_protected_rel(rel) or \
                not isinstance(sha, str) or len(sha) != 64 or \
                any(c not in "0123456789abcdef"
                    for c in sha.lower()):
            return {"state": "error",
                    "message": "update extraction gave an "
                               "unusable file inventory"}
    if len({rel.lower() for rel in files}) != len(files):
        return {"state": "error",
                "message": "update extraction gave duplicate "
                           "file entries"}
    marker = {
        "version": version,
        "sha256": actual_sha,
        "notes": _flatten_text(info.get("notes")),
        "min_version": min_version,
        "staged_at": _now_iso(),
        "files": {rel: sha.lower() for rel, sha in files.items()},
    }
    # Mac seam: a bundle extractor carries its bundle name and
    # kind, so the marker says what was staged; the Windows
    # extractor carries neither, so a Windows marker is
    # unchanged.
    for _key in ("bundle", "kind"):
        _value = extracted.get(_key)
        if isinstance(_value, str) and _value.strip() and \
                "/" not in _value and "\\" not in _value:
            marker[_key] = _flatten_text(_value, 128).strip()
    stage_dir = staging_dir if staging_dir is not None \
        else _staging_dir()
    marker_path = stage_dir / _MARKER_NAME
    store_base.atomic_write(
        marker_path, json.dumps(marker, indent=2))
    _log(f"update {version} staged "
         f"({len(extracted['files'])} files, sha256 verified)")
    return {"state": "staged", "version": version,
            "files": len(extracted["files"])}


def _download_and_stage(info: dict, extract=None,
                        staging_dir=None, on_progress=None,
                        allow_on_unknown_metered: bool = False) -> dict:
    if not _RUN_LOCK.acquire(blocking=False):
        return {"state": "error",
                "message": "an update download is already in "
                           "progress - wait for it to finish "
                           "before starting another"}
    try:
        return _download_and_stage_impl(
            info, extract=extract, staging_dir=staging_dir,
            on_progress=on_progress,
            allow_on_unknown_metered=allow_on_unknown_metered)
    finally:
        _RUN_LOCK.release()
