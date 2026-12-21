"""Native-messaging host (click-anywhere Batch 1, Plan 9 §1.2, M-7/M-10/M-12/M-13).

Own code — nothing adopted (Parent-ruled (licence, 2026-11-14)).

Stdio, 4-byte length-prefixed JSON (the native-messaging protocol),
every message carrying ``"v": 1`` (v1 accepts v1 only). Stateless:
the extension holds only a cache rebuilt from the handshake on every
reconnect. State lives in VYUK's main process, reached over the
localhost HTTP channel (``browser_host_channel``).

Startup (win32 only) calls ``SetProcessDpiAwarenessContext(-4)`` and
records whether the per-monitor-v2 rung succeeded; the level travels
in the handshake REQUEST. On Linux the call is skipped and the level
is ``"unknown"`` — recorded honestly, never faked.

Chrome's appended argv (origin + ``--parent-window``) is accepted and
ignored except logging the origin. The host module takes no argv of
its own.

Spawn (see ``browser_extension/host_launcher.c``): the C stub spawns
``python.exe -m core.browser.bridge_host`` with working directory =
the VYUK install root, ``PYTHONPATH=<install root>`` and
``PYTHONUNBUFFERED=1``.

Token rotation (P-9, Q-2, Q-9): on 403 OR connection-refused/reset
on ``/events`` (or any channel call) the host re-reads the rendezvous
file and re-handshakes ONCE. On success the goal PAUSES and RE-GATES
on resume — exposed as the return/status value
``{"rotated": True, "pause_and_regate": True}`` the main process acts
on; the host itself never re-dispatches. If the re-read fails: file
absent -> "VYUK not running — start the app"; file present but the
re-handshake fails -> "VYUK restarted — re-handshaking".

Message budget (M-13): host->browser per-message cap 256 KB,
browser->host cap 1 MB, chunk 256 KB, per-element text cap 1 KB
(truncate with a ``"truncated"`` flag). A message over its cap is
never sent; snapshots over the cap are chunked with sequence numbers.

Convert commands (S-8) carry ``{v, kind: "convert",
observation_pass_id, latest_pass_id}`` — the host converts only when
the two pass ids are equal, else refuses "observation superseded —
re-observe". The actual viewport->screen math lives in
``core/browser/viewport_convert.py`` (a separate Batch 1 piece):
it is imported if present, else converts refuse with "conversion
module unavailable". The conversion is NOT reimplemented here.
"""

import collections
import ctypes
import http.client
import json
import os
import math
import queue
import struct
import time
import sys
import threading
import uuid
from pathlib import Path

# -- message budget (M-13) ---------------------------------------------
HOST_TO_BROWSER_CAP = 256 * 1024
BROWSER_TO_HOST_CAP = 1024 * 1024
CHUNK_SIZE = 256 * 1024
ELEMENT_TEXT_CAP = 1024

_TOKEN_HEADER = "X-VYUK-Browser-Token"
_RENDEZVOUS_NAME = "browser_host.json"
_LONG_POLL_CLIENT_TIMEOUT_S = 35.0
_NO_MESSAGE = object()

# SetProcessDpiAwarenessContext: DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
_DPI_AWARENESS_CONTEXT_V2 = -4

# Largest over-cap payload read_message drains before refusing
# (Tier 5 C-M9): beyond this the stream cannot be reframed, and
# the host exits rather than blocking forever on a drain.
_OVER_CAP_DRAIN_LIMIT = 16 * 1024 * 1024

# Host-side observation element cap (Tier 5 C-M9): a frame's
# element list past this is truncated with a flag, never sent
# whole to the channel.
_OBSERVATION_ELEMENT_CAP = 2000
_OBSERVATION_FRAME_CAP = 512
_TEXT_BOX_CAP = 64
_CHANNEL_REPLY_CAP = 2 * 1024 * 1024


def _app_data_dir() -> Path:
    """The app-data dir for browser-leg state files.

    Windows: %APPDATA% (roaming). macOS (Phase 5): the VYUK dir
    under ~/Library/Application Support — the same home
    core/config.py uses for DATA_DIR, minus /data. A bare
    ~/AppData/Roaming on a Mac would be a stray folder a user
    never expects; the channel, the native host, the denylist
    and the site grants all share this one rule, so they keep
    agreeing with each other on every platform."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "VYUK"
    return Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming"))


def rendezvous_path() -> Path:
    """Full path of the rendezvous file (app data)."""
    return _app_data_dir() / _RENDEZVOUS_NAME


def read_rendezvous() -> dict:
    """Read ``<app data>/browser_host.json`` (``{port, token, pid,
    started}``). Raises :class:`FileNotFoundError` when VYUK has not
    written one — the caller reports "VYUK not running — start the
    app", never a silent hang. A corrupt file raises
    :class:`ValueError` with the same honest wording (Tier 5
    C-M10: a half-written rendezvous used to kill the host with a
    traceback)."""
    path = rendezvous_path()
    def _no_dupes(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError("duplicate key")
            out[key] = value
        return out
    try:
        if path.stat().st_size > 65536:
            raise ValueError("rendezvous file is too large")
        data = json.loads(path.read_text(encoding="utf-8"),
                          object_pairs_hook=_no_dupes)
        if not isinstance(data, dict):
            raise ValueError("rendezvous is not an object")
        port = data.get("port")
        if not isinstance(port, int) or isinstance(port, bool) \
                or not 49152 <= port <= 49252:
            raise ValueError("rendezvous port is not usable")
        token = data.get("token")
        if not isinstance(token, str) or not token \
                or len(token) > 256 or any(
                    not (ch.isascii() and ch.isalnum())
                    for ch in token):
            raise ValueError("rendezvous token is missing")
        pid = data.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool) \
                or pid <= 0 or not _pid_alive(pid):
            raise ValueError("rendezvous pid is not a live VYUK")
        started = data.get("started")
        if isinstance(started, bool) or not isinstance(
                started, (int, float)) \
                or not math.isfinite(started) or started <= 0 \
                or started > time.time() + 300:
            raise ValueError("rendezvous start time is not usable")
        return data
    except FileNotFoundError:
        raise FileNotFoundError(
            "VYUK not running — start the app (no browser rendezvous file "
            f"at {path})"
        ) from None
    except (ValueError, OSError) as exc:
        raise ValueError(
            "VYUK's browser rendezvous file is unreadable "
            f"({path}: {exc}) — restart VYUK so it writes a fresh one"
        ) from None


def _pid_alive(pid) -> bool:
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                status = ctypes.c_ulong(0)
                if not kernel32.GetExitCodeProcess(
                        handle, ctypes.byref(status)):
                    return False
                return status.value == 259
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def detect_dpi_awareness() -> str:
    """The host's DPI-awareness level: ``"per-monitor-v2" |
    "per-monitor-v1" | "system" | "unaware" | "unknown"``.

    win32 only: calls ``SetProcessDpiAwarenessContext(-4)`` (the
    per-monitor-v2 rung, ``main.py:39``'s rung) and records whether it
    succeeded; on failure reads the current level via
    ``shcore.GetProcessDpiAwareness``. On Linux the call is skipped
    and the level is ``"unknown"`` — recorded honestly, never faked.
    """
    if sys.platform != "win32":
        return "unknown"
    try:
        user32 = ctypes.windll.user32
        ok = user32.SetProcessDpiAwarenessContext(_DPI_AWARENESS_CONTEXT_V2)
        if ok:
            return "per-monitor-v2"
    except Exception:  # noqa: BLE001 — fall through to the read path
        pass
    try:
        shcore = ctypes.windll.shcore
        level = ctypes.c_int(0)
        result = shcore.GetProcessDpiAwareness(0, ctypes.byref(level))
        if result == 0:  # S_OK
            return {0: "unaware", 1: "system", 2: "per-monitor-v1"}.get(
                level.value, "unknown")
    except Exception:  # noqa: BLE001 — unknown is the honest answer
        pass
    return "unknown"


# -- native-messaging framing ------------------------------------------
def encode_message(message: dict) -> bytes:
    """4-byte little-endian length-prefixed JSON. Raises
    :class:`ValueError` when the payload is over the 256 KB
    host->browser cap — a message over its cap is never sent."""
    payload = json.dumps(message, ensure_ascii=False).encode("utf-8")
    if len(payload) > HOST_TO_BROWSER_CAP:
        raise ValueError(
            f"message over the 256 KB host->browser cap ({len(payload)} bytes) — chunk it")
    return struct.pack("<I", len(payload)) + payload


def _read_exact(stream, count: int) -> bytes:
    chunks = []
    remaining = count
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            raise EOFError("stdin closed mid-message")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_message(stream):
    """Read one length-prefixed message from a binary stream.
    Returns the decoded dict, or None on clean EOF before any byte.
    Raises :class:`ValueError` when the length exceeds the 1 MB
    browser->host cap — the over-cap payload is drained first
    (bounded: absurd lengths are not drained), so the stream
    stays framed and the caller can refuse the message instead
    of treating it as stdin-closed (Tier 5 C-M9: an oversized
    observation used to kill the host with a clean exit)."""
    header = stream.read(4)
    if not header:
        return None
    if len(header) < 4:
        raise EOFError("stdin closed mid-length-prefix")
    (length,) = struct.unpack("<I", header)
    if length > BROWSER_TO_HOST_CAP:
        if length > _OVER_CAP_DRAIN_LIMIT:
            raise ValueError(
                f"message over the 1 MB browser->host cap ({length} bytes) "
                "and too large to drain — the stream cannot be reframed")
        try:
            _read_exact(stream, length)  # discard the payload, keep framing
        except EOFError:
            # Truncated stream: still an over-cap refusal, not a
            # stdin-closed verdict — the next read reports EOF.
            pass
        raise ValueError(
            f"message over the 1 MB browser->host cap ({length} bytes) "
            "— discarded, refused as an observation, host stays up")
    payload = _read_exact(stream, length)
    try:
        data = json.loads(payload.decode("utf-8", "replace"))
    except RecursionError:
        raise ValueError(
            "native message is nested too deeply - refused, "
            "host stays up") from None
    if not isinstance(data, dict):
        raise ValueError("native message must be a JSON object")
    return data


def chunk_payload(payload: bytes):
    """Split a payload into 256 KB chunks with sequence numbers.
    Returns a list of ``(seq, total, chunk_bytes)``."""
    total = max(1, (len(payload) + CHUNK_SIZE - 1) // CHUNK_SIZE)
    return [(i, total, payload[i * CHUNK_SIZE:(i + 1) * CHUNK_SIZE])
            for i in range(total)]


def truncate_element_text(text: str):
    """Per-element text cap (M-13): 1 KB of text; returns
    ``(text, truncated_flag)``."""
    if text is None:
        return "", False
    text = str(text)
    if len(text.encode("utf-8")) <= ELEMENT_TEXT_CAP:
        return text, False
    clipped = text.encode("utf-8")[:ELEMENT_TEXT_CAP].decode("utf-8", "ignore")
    return clipped, True


# -- channel client -----------------------------------------------------
class ChannelClient:
    """Minimal stdlib client for the localhost channel. Constructed
    from a rendezvous dict; rebuilt from a re-read rendezvous file
    on rotation."""

    def __init__(self, rendezvous: dict):
        self.port = int(rendezvous["port"])
        self.token = rendezvous["token"]

    def _request(self, method, path, body=None, timeout=_LONG_POLL_CLIENT_TIMEOUT_S):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            headers = {_TOKEN_HEADER: self.token,
                       "Content-Type": "application/json"}
            raw = json.dumps(body).encode("utf-8") if body is not None else None
            conn.request(method, path, body=raw, headers=headers)
            resp = conn.getresponse()
            data = resp.read(_CHANNEL_REPLY_CAP + 1)
            if len(data) > _CHANNEL_REPLY_CAP:
                raise http.client.HTTPException(
                    "channel reply over the size cap")
            try:
                payload = json.loads(data.decode("utf-8", "replace")) if data else {}
            except (ValueError, RecursionError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            return resp.status, payload
        finally:
            conn.close()

    def handshake(self, host_id, extension_id, dpi_awareness):
        return self._request("POST", "/handshake", {
            "v": 1, "host_id": host_id, "extension_id": extension_id,
            "dpi_awareness": dpi_awareness,
        }, timeout=10.0)

    def get_events(self):
        return self._request("GET", "/events")

    def post_observation(self, observation):
        return self._request("POST", "/observation", observation, timeout=10.0)

    def post_act_result(self, payload):
        return self._request("POST", "/act-result", payload, timeout=10.0)

    def post_disconnect(self, host_id=None):
        """Tell the channel this host is going away (Tier 5 C-H9),
        so the probe fails fast. Best-effort: any failure is
        swallowed — the host is exiting either way."""
        try:
            return self._request(
                "POST", "/disconnect",
                {"v": 1, "host_id": host_id}, timeout=5.0)
        except Exception:  # noqa: BLE001 — exiting anyway
            return None, {}

    def get_goal(self):
        return self._request("GET", "/goal", timeout=10.0)


# -- the host -----------------------------------------------------------
class BridgeHost:
    """The stateless native host: stdio on one side, the localhost
    channel on the other. ``run()`` returns a status dict the main
    process acts on; it never re-dispatches after a rotation."""

    def __init__(self, host_id=None, extension_id=None):
        self.host_id = host_id or uuid.uuid4().hex
        self.extension_id = extension_id
        self.dpi_awareness = detect_dpi_awareness()
        self.client = None
        self.latest_pass_id = None
        self._client_lock = threading.RLock()
        self._rotation_result = None
        self._stop = threading.Event()
        # The stdio stream the extension is written to, set by
        # run(). _dispatch_command forwards act/observe commands
        # over it; the run loop's replies use the same stream,
        # so writes go through one lock.
        self._stdout = None
        self._stdout_lock = threading.Lock()

    # -- connection + rotation -----------------------------------------
    def connect(self):
        """Read the rendezvous file and handshake. Returns the
        handshake payload. Raises FileNotFoundError (no rendezvous
        file) or RuntimeError (handshake refused, with the reason)."""
        rendezvous = read_rendezvous()
        client = ChannelClient(rendezvous)
        status, payload = client.handshake(
            self.host_id, self.extension_id, self.dpi_awareness)
        if status != 200 or type(payload.get("v")) is not int \
                or payload.get("v") != 1:
            raise RuntimeError(
                f"handshake refused ({status}): {payload.get('error', 'unknown reason')}")
        with self._client_lock:
            self.client = client
            self.latest_pass_id = payload.get("latest_pass_id")
        return payload

    def rotate(self, expected=None):
        """Re-read the rendezvous file and re-handshake ONCE. Returns
        ``{"rotated": True, "pause_and_regate": True}`` on success —
        the goal PAUSES and RE-GATES on resume (the approval died
        with the old process) — or ``{"rotated": False, "reason": ...}``
        with the reason by file presence. Serialised by the client
        lock: the events poller and the native-message handler can
        both hit a rotation trigger for the same dead channel, and
        only the first re-handshakes. A caller naming the client
        that failed (``expected``) gets the stored result when a
        peer already rotated away from that client, instead of
        rotating a second time."""
        with self._client_lock:
            if expected is not None and self.client is not expected:
                if self._rotation_result is not None:
                    return dict(self._rotation_result)
                return {"rotated": True, "pause_and_regate": True}
            return self._rotate_locked()

    def _rotate_locked(self):
        try:
            rendezvous = read_rendezvous()
        except FileNotFoundError:
            return {"rotated": False, "reason": "VYUK not running — start the app"}
        except ValueError as exc:
            # Tier 5 C-M10: a corrupt rendezvous is an honest
            # refusal, not a host crash.
            return {"rotated": False, "reason": str(exc)}
        try:
            client = ChannelClient(rendezvous)
            status, payload = client.handshake(
                self.host_id, self.extension_id, self.dpi_awareness)
        except (ConnectionError, OSError, ValueError):
            return {"rotated": False, "reason": "VYUK restarted — re-handshaking"}
        if status != 200:
            # A DPI refusal is not a rotation: the new process refuses
            # this host outright; surface its reason, do not retry.
            if "dpi_awareness" in str(payload.get("error", "")):
                return {"rotated": False,
                        "reason": str(payload.get("error"))}
            return {"rotated": False, "reason": "VYUK restarted — re-handshaking"}
        self.client = client
        self.latest_pass_id = payload.get("latest_pass_id")
        self._rotation_result = {"rotated": True,
                                 "pause_and_regate": True}
        return dict(self._rotation_result)

    @staticmethod
    def _is_rotation_trigger(exc) -> bool:
        """403s are handled by status, not exception; connection
        failures are the Q-9 trigger."""
        return isinstance(exc, (ConnectionError, OSError, http.client.HTTPException))

    # -- converts (S-8) -------------------------------------------------
    def handle_convert(self, cmd: dict):
        """Convert only when ``observation_pass_id == latest_pass_id``.
        Returns ``{"ok": True, "result": ...}`` or ``{"ok": False,
        "reason": ...}``."""
        obs_id = cmd.get("observation_pass_id")
        if not isinstance(obs_id, str) or not obs_id:
            return {"ok": False, "reason": "observation superseded — re-observe"}
        if self.latest_pass_id is None \
                or obs_id != self.latest_pass_id:
            return {"ok": False, "reason": "observation superseded — re-observe"}
        claimed = cmd.get("latest_pass_id")
        if claimed is not None and claimed != obs_id:
            return {"ok": False, "reason": "observation superseded — re-observe"}
        try:
            from . import viewport_convert as _vc  # noqa: PLC0415 — owned by another Batch 1 piece
        except ImportError:
            return {"ok": False, "reason": "conversion module unavailable"}
        # The real entry point is convert_viewport_to_screen(observation);
        # the older names are kept as fallbacks for test stubs.
        convert = (getattr(_vc, "convert_viewport_to_screen", None)
                   or getattr(_vc, "convert", None)
                   or getattr(_vc, "viewport_to_screen", None)
                   or getattr(_vc, "convert_point", None))
        if not callable(convert):
            return {"ok": False, "reason": "conversion module unavailable"}
        try:
            # The command may embed the observation payload under
            # "observation"; otherwise the command itself carries the
            # conversion terms (pass ids + DOM/window terms).
            return {"ok": True, "result": convert(cmd.get("observation") or cmd)}
        except Exception as exc:  # noqa: BLE001 — a failed convert refuses, never crashes the host
            return {"ok": False, "reason": f"conversion failed: {exc}"}

    # -- native messages from the extension ------------------------------
    @staticmethod
    def _truncate_observation(obs):
        if not isinstance(obs, dict):
            return obs
        stack = collections.deque()
        records = obs.get("observations")
        if isinstance(records, list):
            if len(records) > _OBSERVATION_FRAME_CAP:
                obs["observations"] = records[:_OBSERVATION_FRAME_CAP]
                obs["observations_truncated"] = True
                records = obs["observations"]
            for record in records:
                if not isinstance(record, dict):
                    continue
                frames = record.get("frames")
                if isinstance(frames, list):
                    for frame in frames:
                        stack.append((frame, 0))
        visited = 0
        while stack:
            frame, depth = stack.popleft()
            visited += 1
            if visited > _OBSERVATION_FRAME_CAP:
                if isinstance(frame, dict):
                    frame["elements"] = []
                    frame["frames"] = []
                    frame["frames_truncated"] = True
                continue
            if not isinstance(frame, dict):
                continue
            if depth > 32:
                frame["frames"] = []
                frame["frames_truncated"] = True
                continue
            elements = frame.get("elements")
            if isinstance(elements, list):
                if len(elements) > _OBSERVATION_ELEMENT_CAP:
                    frame["elements"] = elements[:_OBSERVATION_ELEMENT_CAP]
                    frame["elements_truncated"] = True
                for el in frame["elements"]:
                    if not isinstance(el, dict):
                        continue
                    if isinstance(el.get("name"), str):
                        text, truncated = truncate_element_text(el["name"])
                        el["name"] = text
                        if truncated:
                            el["name_truncated"] = True
                    boxes = el.get("text_boxes")
                    if isinstance(boxes, list) \
                            and len(boxes) > _TEXT_BOX_CAP:
                        el["text_boxes"] = boxes[:_TEXT_BOX_CAP]
                        el["text_boxes_truncated"] = True
                        boxes = el["text_boxes"]
                    for box in (boxes if isinstance(boxes, list)
                                else []):
                        if isinstance(box, dict) and isinstance(
                                box.get("text"), str):
                            text, truncated = truncate_element_text(
                                box["text"])
                            box["text"] = text
                            if truncated:
                                box["truncated"] = True
            sub_frames = frame.get("frames")
            if isinstance(sub_frames, list):
                for sub in sub_frames:
                    stack.append((sub, depth + 1))
        return obs

    def handle_native_message(self, message: dict):
        """One message arrived over stdio from the extension. Returns
        a reply dict to write back, or None. The token never leaves
        the host: the extension asks the host, and the host asks the
        channel."""
        kind = message.get("kind")
        client = self.client
        if type(message.get("v")) is not int or message.get("v") != 1:
            return {"v": 1, "kind": "error", "error": "message v must be 1"}
        if not isinstance(kind, str):
            return {"v": 1, "kind": "error",
                    "error": "native message kind must be text"}
        if kind == "observation":
            pass_id = message.get("observation_pass_id")
            if pass_id is not None and (
                    not isinstance(pass_id, str) or not pass_id
                    or len(pass_id) > 128):
                return {"v": 1, "kind": "error",
                        "error": "observation_pass_id must be short text"}
            if client is None:
                return {"v": 1, "kind": "error", "error": "not connected — handshake first"}
            obs = self._truncate_observation(dict(message))
            try:
                status, payload = client.post_observation(obs)
            except (ConnectionError, OSError, http.client.HTTPException) as exc:
                return {"v": 1, "kind": "rotation", "status": self._rotate_after(exc, client)}
            if status == 403:
                return {"v": 1, "kind": "rotation", "status": self.rotate(expected=client)}
            if status != 200:
                return {"v": 1, "kind": "error",
                        "error": f"POST /observation failed ({status})"}
            if obs.get("observation_pass_id") is not None:
                with self._client_lock:
                    if self.client is client:
                        self.latest_pass_id = obs["observation_pass_id"]
            return {"v": 1, "kind": "observation-ack",
                    "latest_pass_id": payload.get("latest_pass_id")}
        if kind == "act-result":
            # The extension answered an act command: forward the
            # answer to the channel, where the waiter on that
            # command_id is holding. A failed forward is a
            # rotation (the channel moved) or an honest error —
            # never a silent drop.
            command_id = message.get("command_id")
            if not isinstance(command_id, str) or not command_id \
                    or len(command_id) > 128:
                return {"v": 1, "kind": "error",
                        "error": "act-result needs a command_id"}
            if message.get("result") is not None and not isinstance(
                    message.get("result"), dict):
                return {"v": 1, "kind": "error",
                        "error": "act-result result must be an object"}
            if client is None:
                return {"v": 1, "kind": "error", "error": "not connected — handshake first"}
            try:
                status, _payload = client.post_act_result({
                    "v": 1, "command_id": message.get("command_id"),
                    "result": message.get("result") or {},
                })
            except (ConnectionError, OSError, http.client.HTTPException) as exc:
                return {"v": 1, "kind": "rotation", "status": self._rotate_after(exc, client)}
            if status == 403:
                return {"v": 1, "kind": "rotation", "status": self.rotate(expected=client)}
            if status != 200:
                return {"v": 1, "kind": "error",
                        "error": f"POST /act-result failed ({status})"}
            return {"v": 1, "kind": "act-result-ack",
                    "command_id": message.get("command_id")}
        if kind == "goal-status":
            # The orphaned-alarm clearer (N-19, R-7) asks through here:
            # the host GETs /goal and applies alarm_clear_decision.
            if client is None:
                return {"v": 1, "kind": "error", "error": "not connected — handshake first"}
            try:
                from .browser_host_channel import alarm_clear_decision
                status, payload = client.get_goal()
            except (ConnectionError, OSError, http.client.HTTPException) as exc:
                return {"v": 1, "kind": "rotation", "status": self._rotate_after(exc, client)}
            if status == 403:
                return {"v": 1, "kind": "rotation", "status": self.rotate(expected=client)}
            if status != 200:
                return {"v": 1, "kind": "error", "error": "GET /goal failed"}
            goal = payload.get("goal")
            with self._client_lock:
                if self.client is client:
                    self.latest_pass_id = payload.get("latest_pass_id")
                latest_pass_id = self.latest_pass_id
            return {"v": 1, "kind": "goal-status", "goal": goal,
                    "alarm": alarm_clear_decision(goal),
                    "latest_pass_id": latest_pass_id}
        if kind == "hello":
            return {"v": 1, "kind": "hello", "host_id": self.host_id,
                    "dpi_awareness": self.dpi_awareness}
        return {"v": 1, "kind": "error", "error": f"unknown native message kind {kind!r}"}

    def _rotate_after(self, exc, expected=None):
        if self._is_rotation_trigger(exc):
            return self.rotate(expected=expected)
        return {"rotated": False, "reason": str(exc)}

    # -- main loop --------------------------------------------------------
    def run(self, stdin=None, stdout=None):
        """Handshake, then bridge stdio <-> channel until stdin closes
        or a rotation pauses the goal. Returns a status dict:

        - ``{"ok": True, "reason": "stdin closed"}`` — clean end;
        - ``{"rotated": True, "pause_and_regate": True}`` — rotation
          succeeded; the goal pauses and re-gates, the host never
          re-dispatches;
        - ``{"rotated": False, "reason": ...}`` — rotation failed;
        - ``{"ok": False, "reason": ...}`` — could not start.
        """
        stdin = stdin if stdin is not None else sys.stdin.buffer
        stdout = stdout if stdout is not None else sys.stdout.buffer
        self._stdout = stdout
        try:
            self.connect()
        except FileNotFoundError as exc:
            return {"ok": False, "reason": str(exc)}
        except RuntimeError as exc:
            return {"ok": False, "reason": str(exc)}
        except (ValueError, OSError) as exc:
            # Tier 5 C-M10: a corrupt rendezvous (ValueError) or a
            # refused channel (OSError) is an honest failure, not
            # a traceback out of the host process.
            return {"ok": False, "reason": str(exc)}

        inbound = queue.Queue()
        events_q = queue.Queue()

        def _stdin_reader():
            # Tier 5 C-M9: an over-cap or malformed message is
            # refused in-loop (read_message already drained its
            # payload, so the stream stays framed) — never
            # treated as stdin-closed, so the host stays up for
            # the next message. Only EOF / a real stdin error
            # ends the host.
            try:
                while not self._stop.is_set():
                    try:
                        message = read_message(stdin)
                    except (ValueError, RecursionError) as exc:
                        print(f"bridge_host: refused a native message "
                              f"({exc})", file=sys.stderr, flush=True)
                        continue
                    if message is None:
                        break
                    inbound.put(message)
            except (EOFError, OSError):
                pass
            finally:
                inbound.put(None)  # stdin closed

        def _events_poller():
            # Holds GET /events (30 s long-poll); re-issues immediately
            try:
                # on empty timeout, per the plan.
                while not self._stop.is_set():
                    client = self.client
                    if client is None:
                        events_q.put(("error",
                                      {"ok": False, "reason": "not connected"},
                                      None))
                        return
                    try:
                        status, payload = client.get_events()
                    except (ConnectionError, OSError, http.client.HTTPException) as exc:
                        if self._is_rotation_trigger(exc):
                            events_q.put(("rotation",
                                          self.rotate(expected=client),
                                          client))
                            return
                        events_q.put(("error",
                                      {"ok": False, "reason": str(exc)},
                                      client))
                        return
                    if status == 403:
                        events_q.put(("rotation",
                                      self.rotate(expected=client), client))
                        return
                    if status != 200:
                        events_q.put(("error", {"ok": False,
                                                "reason": f"GET /events failed ({status})"},
                                      client))
                        return
                    if type(payload.get("v")) is not int \
                            or payload.get("v") != 1 \
                            or "command" not in payload:
                        events_q.put(("error", {"ok": False,
                                                "reason": "GET /events answered oddly"},
                                      client))
                        return
                    cmd = payload.get("command")
                    if cmd is not None:
                        events_q.put(("command", cmd, client))

            except Exception as exc:
                events_q.put(("error",
                              {"ok": False, "reason": str(exc)},
                              self.client))
                return

        threading.Thread(target=_stdin_reader, name="vyuk-host-stdin", daemon=True).start()
        threading.Thread(target=_events_poller, name="vyuk-host-events", daemon=True).start()

        def _finish(status, disconnect_client=None):
            self._notify_disconnect(disconnect_client)
            return status

        while not self._stop.is_set():
            try:
                message = inbound.get(timeout=0.05)
            except queue.Empty:
                message = _NO_MESSAGE
            if message is not _NO_MESSAGE:
                if message is None:
                    self._stop.set()
                    return _finish({"ok": True, "reason": "stdin closed"})
                reply = self.handle_native_message(message)
                if reply is not None:
                    try:
                        framed = encode_message(reply)
                    except ValueError:
                        # Tier 5 C-L5: an over-cap reply used to
                        # raise out of the run loop and kill the
                        # host — send a capped error instead.
                        framed = encode_message({
                            "v": 1, "kind": "error",
                            "error": ("reply over the 256 KB "
                                      "host->browser cap — refused")})
                    with self._stdout_lock:
                        try:
                            stdout.write(framed)
                            stdout.flush()
                        except (OSError, ValueError):
                            pass
            # Then drain channel events.
            try:
                while True:
                    tag, value, client = events_q.get_nowait()
                    if tag == "rotation":
                        self._stop.set()
                        return _finish(value, disconnect_client=client)
                    if tag == "error":
                        self._stop.set()
                        return _finish(value, disconnect_client=client)
                    if tag == "command":
                        self._dispatch_command(value, client=client)
            except queue.Empty:
                pass
        return _finish({"ok": True, "reason": "stopped"})

    def _notify_disconnect(self, client=None):
        """Best-effort POST /disconnect (Tier 5 C-H9): the
        channel clears its handshake timestamp so the probe
        fails fast. No client yet (connect failed) means
        nothing to notify. A named client is notified as
        itself: after a rotation the disconnect belongs to the
        old channel, never to the one just rotated to."""
        target = client if client is not None else self.client
        if target is None:
            return
        try:
            target.post_disconnect(self.host_id)
        except Exception:  # noqa: BLE001 — exiting anyway
            pass

    def _dispatch_command(self, cmd: dict, client=None):
        """A command arrived from the main process over /events.
        Replies go to the client the command arrived on, so a
        rotation in between cannot deliver one channel's answer
        to another."""
        if not isinstance(cmd, dict):
            return
        if client is None:
            client = self.client
        if cmd.get("kind") == "convert":
            result = self.handle_convert(cmd)
            # The result returns upstream over POST /observation — the
            # only upstream endpoint — tagged as a convert-result.
            try:
                if client is not None:
                    client.post_observation({
                        "v": 1, "kind": "convert-result",
                        "observation_pass_id":
                            cmd.get("observation_pass_id"),
                        "result": result,
                    })
            except (ConnectionError, OSError, http.client.HTTPException):
                pass
            return
        if cmd.get("kind") == "clear-alarm":
            # The main process sends "clear-alarm" on the next /events
            # poll when a goal ends (secondary to the N-19 clearer).
            return
        # Act / observe commands (Phase 3, extension-first) are
        # forwarded to the extension over stdio as native messages
        # — the extension dispatches them (background.js dispatch)
        # and answers with an observation or an act-result. The
        # host itself only bridges; the answer comes back as a
        # native message and is handled in handle_native_message.
        # Unknown kinds are forwarded too: the extension refuses
        # what it does not know, honestly, rather than the host
        # guessing.
        if self._stdout is None:
            self._fail_undispatched(cmd, client)
            return
        try:
            framed = encode_message(cmd)
        except ValueError:
            # Tier 5 C-L4: an over-cap command used to be silently
            # dropped — the waiter then timed out after 30 s with
            # a generic message. Post an honest error result for
            # the command_id instead, so the waiter fails at once.
            command_id = cmd.get("command_id")
            if command_id and client is not None:
                try:
                    client.post_act_result({
                        "v": 1, "command_id": command_id,
                        "result": {"ok": False, "error": (
                            "command over the 256 KB host->browser "
                            "cap — refused, nothing was done")},
                    })
                except (ConnectionError, OSError,
                        http.client.HTTPException):
                    pass
            return  # over the host->browser cap: never sent
        with self._stdout_lock:
            try:
                self._stdout.write(framed)
                self._stdout.flush()
            except (OSError, ValueError):
                self._fail_undispatched(cmd, client)

    def _fail_undispatched(self, cmd, client):
        if client is None or not isinstance(cmd, dict):
            return
        try:
            if cmd.get("kind") == "act" and cmd.get("command_id"):
                client.post_act_result({
                    "v": 1, "command_id": cmd.get("command_id"),
                    "result": {"ok": False, "error": (
                        "the browser link was lost before the "
                        "command reached the add-on - nothing "
                        "was done")},
                })
            elif cmd.get("kind") == "observe":
                client.post_observation({
                    "v": 1, "kind": "observation",
                    "observation_pass_id":
                        cmd.get("observation_pass_id"),
                    "error": ("the browser link was lost before "
                              "the observe reached the add-on - "
                              "nothing was observed"),
                })
        except (ConnectionError, OSError, http.client.HTTPException):
            pass


def main(argv=None):
    """Entry point: ``python.exe -m core.browser.bridge_host``.
    Chrome's appended argv (origin + ``--parent-window``) is accepted
    and ignored except logging the origin; the host takes no argv of
    its own."""
    argv = list(sys.argv[1:] if argv is None else argv)
    origin = argv[0] if argv else None
    if origin and isinstance(origin, str) and origin.startswith(
            ("chrome-extension://", "moz-extension://")) \
            and all(ch.isalnum() or ch in "-_./:" for ch in origin) \
            and len(origin) <= 128:
        print(f"bridge_host: chrome origin {origin}", file=sys.stderr, flush=True)
    elif origin:
        print("bridge_host: unrecognised origin argument ignored",
              file=sys.stderr, flush=True)
    extension_id = None
    if origin and isinstance(origin, str):
        for prefix in ("chrome-extension://", "moz-extension://"):
            if origin.startswith(prefix):
                candidate = origin[len(prefix):].strip("/")
                if candidate and len(candidate) <= 128 and all(
                        ch.isascii() and (ch.isalnum()
                                          or ch in "@._-")
                        for ch in candidate):
                    extension_id = candidate
                break
    host = BridgeHost(extension_id=extension_id)
    status = host.run()
    if status.get("rotated") is True:
        print(f"bridge_host: rotated — goal pauses and re-gates: {status}",
              file=sys.stderr, flush=True)
        return 0
    if status.get("ok"):
        return 0
    print(f"bridge_host: {status.get('reason', status)}", file=sys.stderr, flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
