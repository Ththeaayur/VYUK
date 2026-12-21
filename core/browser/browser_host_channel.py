"""VYUK <-> native-host localhost channel (click-anywhere Batch 1,
Plan 9 §1.2, N-3/P-9/Q-2/Q-9/Q-10/R-23/R-24).

Own code — nothing adopted (Parent-ruled (licence, 2026-11-14)).

A dedicated ``ThreadingHTTPServer`` in VYUK's main process, bound to
127.0.0.1 ONLY, following the companion-server pattern
(``core/companion.py``: ``ThreadingHTTPServer`` at :125/:441, the
``_pick_port`` scan shape at :315-321, random 32-byte tokens per start
at :45, the named daemon thread at :470-474).

Rendezvous: ``<app data>/browser_host.json`` — ``{port, token, pid,
started}`` — written at EVERY start with a fresh per-start random
32-byte token. The path is resolved by the tree's app-data pattern
(``os.environ.get("APPDATA") or str(Path.home() / "AppData" /
"Roaming")``) — never from the HKCU key.

Trust boundary (R-24, stated honestly): the rendezvous file's
plaintext token IS a new on-disk secret. It is per-start (a stolen
token dies at the next start), localhost-only, and covered by the
same-user local-machine trust boundary as the ledger, the token
stores and the config in the same app-data dir. A restrictive file
ACL (current user only) is a NAMED hardening follow-up, not v1.

State lives in the main process; the host is stateless. The goal
store is in-memory only — approval dies with the process, so a
restart re-gates (Q-2).

Endpoints (every request carries the token in the
``X-VYUK-Browser-Token`` header; mismatch -> 403):

- POST ``/handshake`` — request ``{v, host_id, extension_id,
  dpi_awareness}``; response ``{v: 1, goal, scope, state_version,
  dpi_awareness}`` echoing the level. Refuses (403) a handshake with
  no level or a level below per-monitor-aware. ``"unknown"`` is
  accepted: on Linux there is no per-monitor DPI-awareness rung to
  report, and the host records the level honestly as ``"unknown"``
  rather than faking one.
- GET ``/events`` — 30 s long-poll: responds immediately when a
  command is queued, else ``{"v": 1, "command": null}`` on timeout.
- POST ``/observation`` — body ``{v, observation_pass_id, ...}``;
  updates the goal's in-memory ``latest_pass_id``. A body with
  ``kind: "act-result"`` and a ``command_id`` is stored as that
  act's answer instead (the host's compat path; the primary
  act-answer endpoint is ``POST /act-result``).
- POST ``/act-result`` — body ``{v, command_id, result}``; stores
  the extension's answer for the waiter on that command_id.
- GET ``/goal`` — ``{goal, state_version, latest_pass_id}``; the live
  goal record (state ``"running" | "paused"``) or ``null`` when no
  goal is running. A PAUSED goal is live.
"""

import json
import math
import os
import sys
import secrets
import socket
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_TOKEN_HEADER = "X-VYUK-Browser-Token"
_DEFAULT_PORT = 49152
_PORT_SCAN_END = 49252
_LONG_POLL_S = 30.0
_PAUSED_ALARM_EXPIRY_S = 30 * 60  # R-7: paused > 30 min -> alarm cleared
_RUNNING_IDLE_EXPIRY_S = 30 * 60
_STOP_DRAIN_S = 0.5
# Act-result entries older than this are evicted (Tier 5 C-L6):
# twice the act timeout, so a late answer still finds its waiter
# on a retry but never piles up unboundedly.
_ACT_RESULT_TTL_S = 60.0
_MAX_BODY_BYTES = 2 * 1024 * 1024
_FUTURE_SKEW_S = 300.0
_MAX_HOSTS = 16
_MAX_QUEUED_COMMANDS = 256
_MAX_DISPATCHED_ACTS = 1024
_DISPATCHED_ACT_TTL_S = 300.0
_MAX_GOAL_BYTES = 32 * 1024
_MAX_RESULTS = 1024
_MAX_COMMAND_BYTES = 256 * 1024
_LINK_LIVE_MAX_AGE_S = 90.0

# DPI-awareness levels, weakest first. "unknown" is not a Windows
# level at all (Linux host) — it is accepted, never faked.
_DPI_LEVELS_BELOW_PER_MONITOR = {"unaware", "system"}
_DPI_LEVELS_ACCEPTED = {"per-monitor-v1", "per-monitor-v2", "unknown"}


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


def _restrict_file_owner_only(path) -> None:
    """Best-effort owner-only permissions for a file carrying a
    secret (Tier 5 C-L8). POSIX: chmod 0600. Windows: a
    current-user-only DACL via SetNamedSecurityInfo (the file
    keeps its owner; everyone else loses all access). Any
    failure is swallowed — the file stays usable, just less
    restricted — because a permission failure must never break
    a start."""
    try:
        os.chmod(path, 0o600)
    except Exception:  # noqa: BLE001 — chmod is advisory on Windows
        pass
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        advapi32 = ctypes.windll.advapi32
        # Build a DACL with one ACE: current user, GENERIC_ALL.
        # Get the current user's SID via GetTokenInformation.
        kernel32 = ctypes.windll.kernel32
        token = wintypes.HANDLE()
        if not kernel32.OpenProcessToken(
                kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
            return
        try:
            size = wintypes.DWORD(0)
            advapi32.GetTokenInformation(
                token, 1, None, 0, ctypes.byref(size))
            buf = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(
                    token, 1, buf, size, ctypes.byref(size)):
                return
            user_sid = ctypes.cast(
                buf, ctypes.POINTER(ctypes.c_void_p))
            # TOKEN_USER starts with a SID_AND_ATTRIBUTES; its first
            # field is the user's SID pointer.
            sid = user_sid[0]
            acl = ctypes.create_string_buffer(1024)
            acl_size = wintypes.DWORD(1024)
            if not advapi32.InitializeAcl(acl, acl_size, 2):
                return
            if not advapi32.AddAccessAllowedAce(
                    acl, 2, 0x10000000, sid):  # GENERIC_ALL
                return
            advapi32.SetNamedSecurityInfoW(
                str(path), 1, 0x00000004, None, None, acl, None)
        finally:
            kernel32.CloseHandle(token)
    except Exception:  # noqa: BLE001 — DACL is best-effort
        pass


def rendezvous_path() -> Path:
    """Full path of the rendezvous file (app data)."""
    return _app_data_dir() / "browser_host.json"


def _parse_updated_at(value):
    """Pause time as an epoch float, from an epoch number or an ISO
    string (``task_ledger._now()`` writes ISO); None when unparsable."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value).timestamp()
        except (ValueError, OverflowError, OSError):
            try:
                parsed = float(value)
            except ValueError:
                return None
        return parsed if math.isfinite(parsed) else None
    return None


def _valid_timeout(value, default=30.0):
    if isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed <= 0:
        return default
    return min(parsed, 300.0)


def alarm_clear_decision(goal_record):
    """Orphaned-alarm clearer (N-19, R-7).

    ``goal_record`` is the record GET /goal would return (or None).
    Returns ``"clear"`` or ``"keep"``:

    - no goal record -> ``"clear"`` (the goal ended);
    - running goal with activity in the last 30 min -> ``"keep"``;
    - running goal idle for over 30 min -> ``"clear"`` (the last
      activity is ``last_activity_at``, else ``updated_at``, else
      ``started_at``; the extension is only connected while a goal
      is actually running, so an idle goal must not hold the wake
      alarm, and the channel ends the record — see ``get_goal``);
    - paused goal paused <= 30 min -> ``"keep"`` (the goal may resume
      and re-gate; the alarm is its wake);
    - paused goal paused > 30 min -> ``"clear"`` (pause time is the
      record's ``updated_at`` — the pause write is the last upsert).

    Paused expiry clears the ALARM, never the goal: the record stays
    paused, and the resume path re-creates the alarm. A record with
    no usable timestamp is kept — the expiry must be proven, never
    guessed.
    """
    if goal_record is None:
        return "clear"
    state = (goal_record or {}).get("state")
    if state == "running":
        last_activity = None
        for field in ("last_activity_at", "updated_at", "started_at"):
            last_activity = _parse_updated_at(goal_record.get(field))
            if last_activity is not None:
                break
        if last_activity is None:
            return "keep"
        if time.time() - min(last_activity,
                              time.time() + _FUTURE_SKEW_S) \
                > _RUNNING_IDLE_EXPIRY_S:
            return "clear"
        return "keep"
    if state == "paused":
        paused_at = _parse_updated_at(goal_record.get("updated_at"))
        if paused_at is None:
            return "keep"
        if time.time() - min(paused_at,
                              time.time() + _FUTURE_SKEW_S) \
                > _PAUSED_ALARM_EXPIRY_S:
            return "clear"
        return "keep"
    # Unknown state: keep — never clear on a record we cannot read.
    return "keep"


class BrowserHostChannel:
    """The localhost channel server. Owns the port, the per-start
    token, the rendezvous file, the command queue and the in-memory
    goal record."""

    def __init__(self):
        self.server = None
        self.thread = None
        self.port = None
        self.token = None
        self.started_at = None
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._stopped = False
        self._dispatched_acts = {}
        self._dispatched_evicted = False
        self._hosts = {}
        self.last_host_activity_at = None
        self._link_generation = 0
        self._cond = threading.Condition(self._lock)
        self._commands = []
        self._goal = None
        self._state_version = 0
        self._latest_pass_id = None
        # Act results (Phase 3, extension-first): a queued act
        # command's answer, keyed by command_id, waited on by
        # extension_route.send_act_command. The extension answers
        # over POST /act-result (or POST /observation with
        # kind "act-result"); the waiter pops the entry.
        self._results = {}
        self._results_cond = threading.Condition(self._lock)
        # Latest observation (Tier 5 C-H8): the channel is the
        # observation CONSUMER — POST /observation stores the
        # whole observation body here (not just its pass id), and
        # extension_route.request_observation waits on it. The
        # observation is the flat frames[].elements list
        # observe.js produces; pick_browser consumes that shape.
        self._latest_observation = None
        self._observation_cond = threading.Condition(self._lock)
        # Last handshake from the native host (epoch float, or
        # None before any extension has connected). The route
        # probe treats "channel up, never handshaken" as not
        # live — a queued act with no extension listening would
        # sit in /events until it timed out.
        self.last_handshake_at = None

    # -- port pick (companion _pick_port shape) -----------------------
    @staticmethod
    def _pick_port(start: int):
        """First free port in [start, _PORT_SCAN_END], else None."""
        for port in range(max(1024, int(start)), _PORT_SCAN_END + 1):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
            finally:
                sock.close()
        return None

    # -- lifecycle ----------------------------------------------------
    def start(self):
        """Bind 127.0.0.1, write the rendezvous file with a fresh
        token, serve on the named daemon thread. Returns
        ``(True, "listening on 127.0.0.1:<port>")`` or ``(False, reason
        naming the port range)``. Serialised against stop() by
        the lifecycle lock, so a restart can never interleave
        with a stop still draining."""
        with self._lifecycle_lock:
            return self._start_locked()

    def _start_locked(self):
        with self._lock:
            if self.server is not None:
                return True, f"already listening on 127.0.0.1:{self.port}"
            chosen = self._pick_port(_DEFAULT_PORT)
            if chosen is None:
                return False, (
                    f"Could not listen on 127.0.0.1 (ports {_DEFAULT_PORT}-"
                    f"{_PORT_SCAN_END} are all taken). Free one and try again."
                )
            token = secrets.token_hex(32)  # 32 random bytes, hex

            class _Server(ThreadingHTTPServer):
                daemon_threads = True
                allow_reuse_address = True

            server = None
            bound_port = chosen
            for candidate in range(chosen, _PORT_SCAN_END + 1):
                try:
                    server = _Server(("127.0.0.1", candidate), _ChannelHandler)
                    bound_port = candidate
                    break
                except OSError:
                    server = None
                    continue
            if server is None:
                return False, (
                    f"Could not listen on 127.0.0.1 (ports {chosen}-"
                    f"{_PORT_SCAN_END} are all taken). Free one and try again."
                )
            server.channel = self  # type: ignore[attr-defined]
            thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.2},
                name="vyuk-browser-host", daemon=True)
            self.server = server
            self.thread = thread
            self.port = bound_port
            self.token = token
            self.started_at = time.time()
            self._commands = []
            self._results = {}
            self._latest_observation = None
            self._dispatched_acts = {}
            self._dispatched_evicted = False
            self._hosts = {}
            self.last_handshake_at = None
            self.last_host_activity_at = None
            self._stopped = False
            try:
                thread.start()
                self._write_rendezvous()
            except Exception as exc:
                self.server = None
                self.thread = None
                self.port = None
                self.token = None
                self._stopped = True
                try:
                    server.shutdown()
                    server.server_close()
                except Exception:
                    pass
                return False, (
                    "Could not start the browser host channel "
                    f"({exc}) - nothing is listening.")
            return True, f"listening on 127.0.0.1:{bound_port}"

    def stop(self):
        """Stop serving. The rendezvous file is left in place — a
        restart rewrites it with a fresh token; a stale file is what
        the host's rotation path re-reads. Stopping ends any live
        goal (Tier 5 C-H9): a goal-end command is queued first and
        given a brief drain window so a host holding the /events
        long-poll can forward it to the extension (which clears
        its wake alarm and disconnects) before the server closes,
        the goal record is cleared so a later start never inherits
        a stale goal, and the handshake is cleared so the probe
        reports the route dead at once. Every waiter (act result,
        observation, /events long-poll) is woken once the drain
        window closes, and queueing is refused from then on, so
        no waiter sleeps out its full timeout on a dead channel
        and no stale command dispatches after a restart."""
        with self._lifecycle_lock:
            self._stop_locked()

    def _stop_locked(self):
        with self._cond:
            server, thread = self.server, self.thread
            goal_was_live = self._goal is not None
            if goal_was_live:
                self._commands = [{"v": 1, "kind": "goal-end"}]
                self._cond.notify_all()
            drain_goal_end = any(
                isinstance(cmd, dict) and cmd.get("kind") == "goal-end"
                for cmd in self._commands)
            self.server = None
            self.thread = None
            self.port = None
            self._goal = None
            self._latest_observation = None
            self._hosts = {}
            self.last_handshake_at = None
            self.last_host_activity_at = None
            if not drain_goal_end:
                self._commands = []
        if drain_goal_end and server is not None:
            deadline = time.monotonic() + _STOP_DRAIN_S
            while time.monotonic() < deadline:
                with self._lock:
                    if not self._commands:
                        break
                time.sleep(0.01)
            with self._lock:
                drained = not self._commands
                self._commands = []
            if drained:
                time.sleep(0.05)
        with self._cond:
            self._stopped = True
            self._commands = []
            self._cond.notify_all()
            self._results_cond.notify_all()
            self._observation_cond.notify_all()
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:  # noqa: BLE001 — stop is best-effort
                pass
        if thread is not None:
            thread.join(timeout=2.0)

    def _write_rendezvous(self):
        path = rendezvous_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "port": self.port,
            "token": self.token,
            "pid": os.getpid(),
            "started": self.started_at,
        }
        fd, tmp_name = tempfile.mkstemp(
            prefix=path.name + ".", dir=str(path.parent))
        tmp = Path(tmp_name)
        _restrict_file_owner_only(tmp)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2) + "\n")
        # Tier 5 C-L8: the rendezvous file carries the per-start
        # channel token — owner-only permissions (0600). On
        # Windows the same intent is a current-user-only DACL
        # (best-effort: a failure to tighten leaves the file in
        # place, never breaks the start). The token already
        # rotates every start; this only narrows who can read it.
        _restrict_file_owner_only(tmp)
        os.replace(tmp, path)

    # -- in-process API (main process / tests) ------------------------
    def queue_command(self, cmd):
        """Queue a command for the host's next GET /events poll.
        Returns False when the channel is stopped: a command
        queued on a dead channel would otherwise dispatch stale
        after a later restart."""
        if not isinstance(cmd, dict):
            return False
        try:
            encoded = json.dumps(cmd)
        except (TypeError, ValueError, RecursionError):
            return False
        if len(encoded.encode("utf-8")) > _MAX_COMMAND_BYTES:
            return False
        with self._cond:
            if self._stopped:
                return False
            if len(self._commands) >= _MAX_QUEUED_COMMANDS:
                return False
            self._commands.append(json.loads(encoded))
            self._cond.notify_all()
            return True

    def queue_act_command(self, cmd):
        """Queue an act command and return its command_id (minted
        when absent), or False when the channel is stopped. The
        answer arrives via ``POST /act-result`` and is waited on
        with :meth:`wait_for_act_result`."""
        import secrets as _secrets
        if not isinstance(cmd, dict):
            return False
        cmd = dict(cmd)
        command_id = cmd.get("command_id")
        if command_id is None or command_id == "":
            command_id = _secrets.token_hex(8)
        if not isinstance(command_id, str) or len(command_id) > 128:
            return False
        cmd["command_id"] = command_id
        with self._cond:
            if command_id in self._dispatched_acts \
                    or command_id in self._results:
                return False
            for queued in self._commands:
                if isinstance(queued, dict) \
                        and queued.get("command_id") == command_id:
                    return False
            if not self.queue_command(cmd):
                return False
        return command_id

    def cancel_act_command(self, command_id):
        """Withdraw a queued act command before dispatch. True
        when the act was never handed to the host (still queued,
        or already drained), so nothing was done; False when the
        host already took it, so it may still be carried out."""
        with self._cond:
            key = str(command_id)
            for index, cmd in enumerate(self._commands):
                if isinstance(cmd, dict) and cmd.get("kind") == "act" \
                        and str(cmd.get("command_id")) == key:
                    del self._commands[index]
                    return True
            if key in self._dispatched_acts:
                return False
            return not self._dispatched_evicted

    def cancel_observe_command(self, pass_id):
        """Withdraw a queued observe command before dispatch.
        True when it was still queued and is now removed."""
        with self._cond:
            for index, cmd in enumerate(self._commands):
                if isinstance(cmd, dict) \
                        and cmd.get("kind") == "observe" \
                        and str(cmd.get("observation_pass_id")) \
                        == str(pass_id):
                    del self._commands[index]
                    return True
            return False

    def store_act_result(self, command_id, result):
        """Store an act answer for its waiter (popped on read).
        Tier 5 C-L6: entries are timestamped and evicted past
        twice the act timeout — a result arriving AFTER its
        waiter timed out used to linger in _results forever
        (one entry per late result, unbounded)."""
        if not isinstance(command_id, str) or not command_id:
            return False
        if not isinstance(result, dict):
            result = {"ok": False,
                      "error": "the browser add-on answered oddly"}
        self.touch_goal()
        with self._results_cond:
            self.last_host_activity_at = time.time()
            if command_id in self._results:
                return False
            self._results[command_id] = (time.monotonic(), result)
            cutoff = time.monotonic() - 2 * _ACT_RESULT_TTL_S
            for key in [k for k, (when, _r) in self._results.items()
                        if when < cutoff]:
                self._results.pop(key, None)
            while len(self._results) > _MAX_RESULTS:
                self._results.pop(next(iter(self._results)))
            self._results_cond.notify_all()
            return True

    def wait_for_act_result(self, command_id, timeout=30.0):
        """Wait up to ``timeout`` seconds for the act answer with
        this command_id; the result dict, or None on timeout or
        when the channel stops first."""
        deadline = time.monotonic() + _valid_timeout(timeout)
        with self._results_cond:
            generation = self._link_generation
            while True:
                key = command_id if isinstance(command_id, str) else None
                if key is not None and key in self._results:
                    _when, result = self._results.pop(key)
                    return result
                if self._stopped or generation != self._link_generation:
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._results_cond.wait(timeout=min(remaining, 0.5))

    def store_observation(self, observation):
        """Store the latest observation body (Tier 5 C-H8 consumer).
        ``observation`` is the POST /observation body dict."""
        if not isinstance(observation, dict):
            return False
        self.touch_goal()
        with self._observation_cond:
            self.last_host_activity_at = time.time()
            self._latest_observation = dict(observation)
            self._observation_cond.notify_all()

    def get_latest_observation(self):
        """A copy of the latest stored observation, or None."""
        with self._observation_cond:
            obs = self._latest_observation
            return dict(obs) if isinstance(obs, dict) else None

    def wait_for_observation(self, pass_id=None, timeout=30.0):
        """Wait up to ``timeout`` seconds for an observation (with
        ``observation_pass_id == pass_id`` when given); the
        observation dict, or None on timeout or when the channel
        stops first. A newer stored observation that already
        matches returns at once."""
        deadline = time.monotonic() + _valid_timeout(timeout)
        with self._observation_cond:
            generation = self._link_generation
            while True:
                obs = self._latest_observation
                if isinstance(obs, dict):
                    if pass_id is None or (
                            obs.get("observation_pass_id") == pass_id):
                        return dict(obs)
                if self._stopped or generation != self._link_generation:
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._observation_cond.wait(timeout=min(remaining, 0.5))

    def _note_handshake(self, host_id=None):
        with self._lock:
            if isinstance(host_id, str) and host_id:
                self._hosts.pop(host_id, None)
                self._hosts[host_id] = time.time()
                while len(self._hosts) > _MAX_HOSTS:
                    self._hosts.pop(next(iter(self._hosts)))
            self.last_handshake_at = time.time()
            self.last_host_activity_at = self.last_handshake_at

    def link_live(self, max_age=_LINK_LIVE_MAX_AGE_S):
        with self._lock:
            if not self._hosts:
                return False
            activity = self.last_host_activity_at
            if activity is None:
                return False
            return time.time() - activity <= max_age

    def hosts_connected(self):
        with self._lock:
            return len(self._hosts)

    def note_disconnect(self, host_id=None):
        """The native host went away (Tier 5 C-H9): clear the
        handshake timestamp so extension_probe() fails fast
        instead of reporting a dead route live until the next
        handshake. The goal record is NOT cleared here — the
        goal may resume when the host reconnects; the alarm
        clearer (GET /goal) still governs that. A named host
        removes only itself: a reconnect overlap or a second
        browser must not read as dead because the old host's
        disconnect landed after the new handshake. When the
        last host goes, act/observation waiters wake at once
        instead of sleeping out their timeout on a dead link."""
        with self._cond:
            if isinstance(host_id, str) and host_id:
                self._hosts.pop(host_id, None)
            else:
                return len(self._hosts)
            if self._hosts:
                return len(self._hosts)
            self.last_handshake_at = None
            self.last_host_activity_at = None
            self._link_generation += 1
            self._results_cond.notify_all()
            self._observation_cond.notify_all()
            return 0

    def set_goal(self, goal_dict):
        """Store the live goal record (a copy). Bumps state_version.
        ``None`` clears the goal (goal ended). Clearing also drains
        the queued commands (Tier 5 C-L7): commands queued by the
        ended goal must not dispatch to the next host."""
        if goal_dict is not None and not isinstance(goal_dict, dict):
            return False
        with self._lock:
            if goal_dict is not None:
                if goal_dict.get("state") not in ("running", "paused"):
                    return False
                try:
                    encoded = json.dumps(goal_dict)
                except (TypeError, ValueError, RecursionError):
                    return False
                if len(encoded.encode("utf-8")) > _MAX_GOAL_BYTES:
                    return False
                goal_dict = dict(goal_dict)
                now = time.time()
                for field in ("started_at", "updated_at",
                              "last_activity_at"):
                    if field in goal_dict:
                        parsed = _parse_updated_at(goal_dict[field])
                        if parsed is None:
                            del goal_dict[field]
                        else:
                            goal_dict[field] = min(parsed, now)
                if goal_dict.get("state") == "paused":
                    goal_dict.setdefault("updated_at", now)
            self._goal = dict(goal_dict) if goal_dict is not None else None
            if goal_dict is None:
                self._latest_pass_id = None
                self._latest_observation = None
                self._commands = []
            self._state_version += 1
            return True

    def touch_goal(self):
        """Record activity on the live running goal, so the idle
        expiry in :func:`alarm_clear_decision` only ends a goal
        nothing has used for over 30 minutes."""
        with self._lock:
            if self._goal is not None and (
                    self._goal.get("state") == "running"):
                self._goal["last_activity_at"] = time.time()

    def get_goal(self):
        """A copy of the live goal record, or None when no goal is
        running. A running goal idle for over 30 minutes is ended
        here (record cleared, queued commands drained) so every
        reader — the alarm clearer, the handshake, the next
        begin — sees the same truth: no goal is running."""
        with self._lock:
            if self._goal is not None and (
                    alarm_clear_decision(self._goal) == "clear"
                    and self._goal.get("state") == "running"):
                self._goal = None
                self._latest_pass_id = None
                self._commands = []
                self._state_version += 1
            return dict(self._goal) if self._goal is not None else None

    @property
    def latest_pass_id(self):
        with self._lock:
            return self._latest_pass_id

    @property
    def state_version(self):
        with self._lock:
            return self._state_version

    def alarm_decision(self):
        """The orphaned-alarm decision for the current goal record."""
        return alarm_clear_decision(self.get_goal())

    # -- internals used by the handler --------------------------------
    def _take_command(self, timeout=_LONG_POLL_S):
        """Wait up to ``timeout`` for a queued command; the command or
        None on timeout. Responds immediately when one is queued."""
        deadline = time.monotonic() + timeout
        with self._cond:
            self.last_host_activity_at = time.time()
            while True:
                if self._commands:
                    cmd = self._commands.pop(0)
                    if isinstance(cmd, dict) \
                            and cmd.get("kind") == "act" \
                            and isinstance(cmd.get("command_id"), str):
                        now = time.monotonic()
                        self._dispatched_acts[cmd["command_id"]] = now
                        cutoff = now - _DISPATCHED_ACT_TTL_S
                        for key in [k for k, when in
                                    self._dispatched_acts.items()
                                    if when < cutoff]:
                            self._dispatched_acts.pop(key, None)
                            self._dispatched_evicted = True
                        while len(self._dispatched_acts) > \
                                _MAX_DISPATCHED_ACTS:
                            self._dispatched_acts.pop(
                                next(iter(self._dispatched_acts)))
                            self._dispatched_evicted = True
                    return cmd
                if self._stopped:
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(timeout=min(remaining, 0.5))

    def _note_observation(self, observation_pass_id):
        with self._lock:
            if isinstance(observation_pass_id, str) \
                    and observation_pass_id:
                self._latest_pass_id = observation_pass_id


class _ChannelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # silence default stderr logging
        pass

    # -- helpers ------------------------------------------------------
    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return None
        if length < 0:
            self.close_connection = True
            return None
        if length > _MAX_BODY_BYTES:
            if length <= 16 * 1024 * 1024:
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 65536))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            else:
                self.close_connection = True
            return None
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        def _no_dupes(pairs):
            out = {}
            for key, value in pairs:
                if key in out:
                    raise ValueError("duplicate key")
                out[key] = value
            return out
        try:
            data = json.loads(raw.decode("utf-8", "replace"),
                              object_pairs_hook=_no_dupes)
        except (ValueError, RecursionError):
            return None
        return data if isinstance(data, dict) else None

    def _check_token(self):
        channel = self.server.channel  # type: ignore[attr-defined]
        presented = self.headers.get(_TOKEN_HEADER)
        if not presented or not channel.token or not secrets.compare_digest(
                presented.encode("utf-8", "replace"),
                str(channel.token).encode("utf-8")):
            self.close_connection = True
            self._send_json(403, {"v": 1, "error": "host token mismatch — restart VYUK"})
            return False
        return True

    # -- endpoints ----------------------------------------------------
    def do_POST(self):
        channel = self.server.channel  # type: ignore[attr-defined]
        if self.path == "/handshake":
            if not self._check_token():
                return
            body = self._read_json()
            if body is None:
                self._send_json(400, {"v": 1, "error": "handshake body must be a JSON object"})
                return
            if type(body.get("v")) is not int or body.get("v") != 1:
                self._send_json(400, {"v": 1, "error": "handshake v must be 1"})
                return
            host_id = body.get("host_id")
            if not isinstance(host_id, str) or not host_id \
                    or len(host_id) > 128:
                self._send_json(400, {"v": 1, "error": "handshake needs a host_id"})
                return
            extension_id = body.get("extension_id")
            if not isinstance(extension_id, str) or not extension_id \
                    or len(extension_id) > 128 or any(
                        not (ch.isascii() and (ch.isalnum()
                                               or ch in "@._-"))
                        for ch in extension_id):
                self._send_json(400, {"v": 1, "error": "handshake needs an extension_id"})
                return
            level = body.get("dpi_awareness")
            if not isinstance(level, str) \
                    or level not in _DPI_LEVELS_ACCEPTED:
                self._send_json(403, {
                    "v": 1,
                    "error": (
                        "dpi_awareness below per-monitor-aware — browser goals "
                        "need a per-monitor-aware host "
                        f"(got {level!r})"
                    ),
                })
                return
            goal = channel.get_goal()
            channel._note_handshake(host_id)
            self._send_json(200, {
                "v": 1,
                "goal": goal,
                "scope": (goal or {}).get("scope") if goal else None,
                "state_version": channel.state_version,
                "dpi_awareness": level,
                "latest_pass_id": channel.latest_pass_id,
            })
            return
        if self.path == "/act-result":
            if not self._check_token():
                return
            body = self._read_json()
            if body is None:
                self._send_json(400, {"v": 1, "error": "act-result body must be a JSON object"})
                return
            if type(body.get("v")) is not int or body.get("v") != 1:
                self._send_json(400, {"v": 1, "error": "act-result v must be 1"})
                return
            command_id = body.get("command_id")
            if not isinstance(command_id, str) or not command_id \
                    or len(command_id) > 128:
                self._send_json(400, {"v": 1, "error": "act-result needs a command_id"})
                return
            if body.get("result") is not None and not isinstance(
                    body.get("result"), dict):
                self._send_json(400, {"v": 1, "error": "act-result result must be an object"})
                return
            channel.store_act_result(command_id, body.get("result") or {})
            self._send_json(200, {"v": 1, "stored": True})
            return
        if self.path == "/observation":
            if not self._check_token():
                return
            body = self._read_json()
            if body is None:
                self._send_json(400, {"v": 1, "error": "observation body must be a JSON object"})
                return
            if type(body.get("v")) is not int or body.get("v") != 1:
                self._send_json(400, {"v": 1, "error": "observation v must be 1"})
                return
            pass_id = body.get("observation_pass_id")
            if pass_id is not None and (
                    not isinstance(pass_id, str) or not pass_id
                    or len(pass_id) > 128):
                self._send_json(400, {"v": 1, "error": "observation_pass_id must be short text"})
                return
            if body.get("kind") == "act-result":
                command_id = body.get("command_id")
                if not isinstance(command_id, str) or not command_id \
                        or len(command_id) > 128:
                    self._send_json(400, {"v": 1, "error": "act-result needs a command_id"})
                    return
                if body.get("result") is not None and not isinstance(
                        body.get("result"), dict):
                    self._send_json(400, {"v": 1, "error": "act-result result must be an object"})
                    return
                channel.store_act_result(
                    command_id, body.get("result") or {})
                self._send_json(200, {"v": 1, "stored": True})
                return
            # Tier 5 C-H8 (consumer): store the whole observation,
            # not just its pass id — request_observation waits on
            # it and pick_browser consumes the flat elements list.
            channel.store_observation(body)
            channel._note_observation(body.get("observation_pass_id"))
            self._send_json(200, {"v": 1, "latest_pass_id": channel.latest_pass_id})
            return
        if self.path == "/disconnect":
            # Tier 5 C-H9 (disconnect hook): the native host
            # notifies the channel as it exits (stdin closed), so
            # the probe fails fast instead of trusting a stale
            # handshake for the next act's 30 s timeout.
            if not self._check_token():
                return
            body = self._read_json()
            if body is None:
                self._send_json(400, {"v": 1, "error": "disconnect body must be a JSON object"})
                return
            if type(body.get("v")) is not int or body.get("v") != 1:
                self._send_json(400, {"v": 1, "error": "disconnect v must be 1"})
                return
            host_id = body.get("host_id")
            if not isinstance(host_id, str) or not host_id \
                    or len(host_id) > 128:
                self._send_json(400, {"v": 1, "error": "disconnect needs a host_id"})
                return
            channel.note_disconnect(host_id)
            self._send_json(200, {"v": 1, "disconnected": True})
            return
        self.close_connection = True
        self._send_json(404, {"v": 1, "error": f"unknown endpoint {self.path}"})

    def do_GET(self):
        channel = self.server.channel  # type: ignore[attr-defined]
        if self.path == "/events":
            if not self._check_token():
                return
            cmd = channel._take_command(timeout=_LONG_POLL_S)
            self._send_json(200, {"v": 1, "command": cmd})
            return
        if self.path == "/goal":
            if not self._check_token():
                return
            self._send_json(200, {
                "v": 1,
                "goal": channel.get_goal(),
                "state_version": channel.state_version,
                "latest_pass_id": channel.latest_pass_id,
            })
            return
        self._send_json(404, {"v": 1, "error": f"unknown endpoint {self.path}"})
