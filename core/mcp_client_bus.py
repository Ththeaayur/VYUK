"""MCP client — the bus (split from core/mcp_client.py, Phase B B23)."""
from __future__ import annotations

import asyncio
import logging
import os
import queue
import threading
import time
from typing import Any
# INTENTIONAL cross-part imports (bare-name rule): MCPBus methods and
# get_bus resolve these by bare name; they live in the sibling modules.
from .mcp_client_config import (
    CONNECT_TIMEOUT_S,
    DEFAULT_CALL_TIMEOUT_S,
    _resolve_env_value,
    load_config,
)
from .mcp_client_session import _MemoryTokenStorage, _SDKSession
from .mcp_client_tools import (
    _annotations_of,
    _load_hashes,
    _parameters_of,
    _result_to_text,
    _save_hashes,
    _tool_hash,
    compose_tool_name,
)

# --- SPLIT BODY BELOW (verbatim from core/mcp_client.py) ---


# ---------------------------------------------------------------------------
# The bus
# ---------------------------------------------------------------------------

class _SessionBroken(Exception):
    """Marker: the transport/session broke mid-serve (distinct
    from a connect failure and from a tool's isError result)."""


class _BusStopping(RuntimeError):
    """A shutdown timed out while the bus worker was still alive."""


class _ServerState:
    """Per-server runtime state. Plain attributes: the bus
    thread writes them, sync callers read them; the GIL makes
    single-attribute reads/writes atomic, and every decision
    that needs more than one read re-checks under the lock."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.name: str = cfg["name"]
        #: idle | connecting | ready | dead | disabled
        self.status = "disabled" if not cfg.get("enabled", True) else "idle"
        self.error: str | None = None
        self.tools: list[dict[str, Any]] = []
        self.queue: queue.Queue = queue.Queue()
        #: Set when the state leaves "connecting" (ready or dead).
        self.event = threading.Event()
        self.task_running = False
        self.generation = 0
        self.task_generation = -1


class MCPBus:
    """One bus per process. Owns server processes/sessions on a
    single background thread running an anyio loop; sync callers
    talk to it through queues and events with timeouts.

    Failure isolation (GAPS-29, E-V6): one anyio task group
    hosts every server task, so a failure escaping one task
    would cancel them all — _server_task supervises each
    server (non-cancellation failures mark only that server
    dead) and start() resets stale runtime state on
    (re)start, so a dead session is never reported ready."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._servers, self._config_errors = load_config()
        self._states: dict[str, _ServerState] = {
            name: _ServerState(cfg)
            for name, cfg in self._servers.items()
        }
        self._table: dict[str, dict[str, Any]] = {}
        self._table_lock = threading.Lock()
        #: Composed names whose description hash changed this
        #: session (SE-5.12 runtime half) — classification reads
        #: this to force CONFIRM on changed tools.
        self._changed: set[str] = set()
        self._wanted: set[str] = set()
        self._thread: threading.Thread | None = None
        self._shutdown = threading.Event()
        self._unavailable: str | None = None
        self._hashes: dict[str, str] = _load_hashes()

    # -- lifecycle -----------------------------------------------------

    def _drain_queue(self, st: _ServerState, reason: str) -> None:
        """Cancel every queued request for one server and wake
        its waiter. A queued call must never execute after the
        caller timed out, the server was disabled or removed,
        or the bus shut down."""
        while True:
            try:
                req = st.queue.get_nowait()
            except queue.Empty:
                return
            if isinstance(req, dict) and req.get("kind") in ("call", "list"):
                req["cancelled"] = True
                if req.get("result") is None:
                    req["result"] = (False, reason, "unavailable")
                event = req.get("event")
                if event is not None:
                    event.set()

    def _invalidate_state(self, st: _ServerState,
                          status: str | None = None,
                          reason: str = "The MCP server is unavailable."
                          ) -> None:
        """Bump one server's generation so queued and in-flight
        work from before the bump refuses to execute or publish,
        drain its queue, and wake anyone waiting on it. Caller
        holds _lock."""
        st.generation += 1
        if status is not None:
            st.status = status
        st.event.set()
        self._drain_queue(st, reason)

    def _reset_runtime_state(self) -> None:
        """Clear per-server runtime state before a (re)start
        (GAPS-29, E-V6): a bus thread that died leaves states
        saying "ready" with tools in the table but no live task
        behind them — a restart must never report a dead session
        as ready. Non-disabled servers go back to idle with
        empty tools and no error; the table is cleared (servers
        re-list on reconnect). The description-hash store
        (_changed/_hashes) is session state and is kept. Queued
        requests are cancelled and their waiters woken, so a
        call queued before the restart never executes after it.
        On a first start this is a no-op (states are already
        idle, the table already empty). Caller holds _lock."""
        with self._table_lock:
            self._table.clear()
        for st in list(self._states.values()):
            st.generation += 1
            self._drain_queue(
                st, "The MCP toolbox restarted before the call ran.")
            st.tools = []
            if st.status != "disabled":
                st.status = "idle"
                st.error = None
                st.event.clear()

    def start(self) -> bool:
        """Start the bus thread (idempotent). Returns False with
        _unavailable set when the libraries are absent — the
        caller turns that into a plain-words message. Raises
        _BusStopping rather than claiming success if a timed-out
        shutdown still has a live worker."""
        with self._lifecycle_lock:
            with self._lock:
                if self._thread is not None and self._thread.is_alive():
                    if self._shutdown.is_set():
                        raise _BusStopping(
                            "The MCP toolbox is still shutting down; "
                            "try again shortly.")
                    return True
                if self._unavailable is not None:
                    return False
                try:
                    import anyio  # noqa: F401 — import check only
                    import fastmcp  # noqa: F401
                    import mcp  # noqa: F401
                except Exception as e:  # noqa: BLE001
                    self._unavailable = (
                        "The MCP toolbox libraries are not installed, so "
                        "MCP servers can't run on this install "
                        f"({type(e).__name__}).")
                    return False
                self._shutdown.clear()
                self._reset_runtime_state()
                self._thread = threading.Thread(
                    target=self._thread_main, daemon=True, name="mcp-bus")
                self._thread.start()
                return True

    def shutdown(self) -> None:
        """Stop the bus thread (tests + process teardown).
        Queued calls are cancelled and their waiters woken at
        once, never executed after shutdown. When the worker
        has stopped, runtime state is reset so no server keeps
        reporting ready with no live task behind it; when it
        has not, servers() reports the stopping state and
        restart stays blocked."""
        with self._lifecycle_lock:
            with self._lock:
                self._shutdown.set()
                thread = self._thread
                for st in list(self._states.values()):
                    self._invalidate_state(
                        st,
                        reason="The MCP toolbox shut down before "
                               "the call ran.")
            if thread is not None and thread.is_alive():
                thread.join(timeout=5.0)
            with self._lock:
                if thread is not None and thread.is_alive():
                    logging.getLogger(__name__).warning(
                        "MCP bus worker did not stop within 5 seconds; "
                        "restart is blocked until it exits.")
                else:
                    if self._thread is thread:
                        self._thread = None
                    self._reset_runtime_state()

    def _thread_main(self) -> None:
        import anyio
        anyio.run(self._amain)

    async def _amain(self) -> None:
        import anyio
        async with anyio.create_task_group() as tg:
            while not self._shutdown.is_set():
                with self._lock:
                    wanted = set(self._wanted)
                for name in wanted:
                    with self._lock:
                        st = self._states.get(name)
                        generation = None
                        if (st is not None and st.status == "idle"
                                and not st.task_running
                                and not self._shutdown.is_set()):
                            st.task_running = True
                            generation = st.generation
                            st.task_generation = generation
                    if st is None or generation is None:
                        continue
                    try:
                        tg.start_soon(self._server_task, st, generation)
                    except Exception:  # noqa: BLE001 — group closing
                        with self._lock:
                            if st.task_generation == generation:
                                st.task_running = False
                        if not self._shutdown.is_set():
                            logging.getLogger(__name__).warning(
                                "MCP server '%s' could not be "
                                "started: task group refused it",
                                st.name)
                await anyio.sleep(0.5)
            with self._lock:
                states = tuple(self._states.values())
            for st in states:
                if st.task_running:
                    try:
                        st.queue.put_nowait(
                            {"kind": "__shutdown__",
                             "generation": st.task_generation})
                    except Exception:  # noqa: BLE001 — best effort
                        pass

    # -- server tasks --------------------------------------------------

    def _build_client(self, st: _ServerState) -> Any:
        """Build the client adapter for one server. Raises
        ValueError with a plain-words reason for every
        config-shaped failure (missing env var, unsupported
        auth, missing secret) — the task turns it into dead
        state, never a traceback to the user."""
        cfg = st.cfg
        if cfg["transport"] == "stdio":
            from fastmcp import Client
            from fastmcp.client.transports import StdioTransport

            env: dict[str, str] = {}
            for key, value in cfg.get("env", {}).items():
                resolved = _resolve_env_value(value)
                if resolved is None:
                    raise ValueError(
                        f"Environment variable '{value[1:]}' (used by "
                        f"the '{st.name}' server) is not set.")
                env[key] = resolved
            return Client(StdioTransport(
                command=cfg["command"], args=cfg["args"], env=env or None))
        # Remote.
        auth = cfg.get("auth")
        if auth is None:
            from fastmcp import Client
            from fastmcp.client.transports import StreamableHttpTransport

            return Client(StreamableHttpTransport(
                cfg["url"], headers=cfg.get("headers") or None))
        if auth["type"] == "private_key_jwt":
            # Defense-in-depth only: validation (Gate C, P2-7)
            # rejects private_key_jwt before any config reaches
            # this builder, so a validated config can never
            # arrive here with this type. A programmatically
            # built config that bypasses validation still gets
            # the plain-words refusal, never a silent downgrade.
            # The JWT assertion needs a signing callback, and a
            # JSON config file cannot express one.
            raise ValueError(
                f"The '{st.name}' server uses private_key_jwt auth, "
                "which needs a signing callback the config file "
                "cannot express yet. That auth type is not runnable "
                "in this build.")
        # client_credentials via the raw SDK, issuer= enforced
        # (CVE-2026-115563: the parameter IS the fix).
        from mcp.client.auth.extensions.client_credentials import (
            ClientCredentialsOAuthProvider,
        )

        secret = os.environ.get(auth["client_secret_env"])
        if not secret:
            raise ValueError(
                f"Environment variable '{auth['client_secret_env']}' "
                f"(the '{st.name}' server's client secret) is not set.")
        provider = ClientCredentialsOAuthProvider(
            server_url=cfg["url"],
            storage=_MemoryTokenStorage(),
            client_id=auth["client_id"],
            client_secret=secret,
            issuer=auth["issuer"],
        )
        return _SDKSession(cfg["url"], provider, cfg.get("headers") or {})

    def _state_current(self, st: _ServerState,
                       generation: int) -> bool:
        with self._lock:
            return self._states.get(st.name) is st \
                and st.generation == generation

    def _claim_request(self, st: _ServerState, generation: int,
                       req: dict[str, Any]) -> bool:
        """Atomically claim one queued request for execution, or
        refuse it. A request the caller already timed out on, a
        request past its deadline, and a request queued before
        a disable, removal, restart or shutdown never execute;
        the waiter is woken with the honest result instead. The
        claim and the caller's timeout-cancel take the same
        lock, so exactly one of them wins."""
        with self._lock:
            refusal = None
            if req.get("cancelled"):
                refusal = (False,
                           f"The '{st.name}' server did not "
                           "answer in time.", "timeout")
            elif req.get("deadline") is not None \
                    and time.monotonic() > req["deadline"]:
                refusal = (False,
                           f"The '{st.name}' server did not "
                           "answer in time.", "timeout")
            elif self._states.get(st.name) is not st \
                    or st.generation != generation \
                    or req.get("generation", generation) != generation \
                    or st.status == "disabled" \
                    or self._shutdown.is_set():
                refusal = (False,
                           f"The '{st.name}' server is unavailable.",
                           "unavailable")
            if refusal is None:
                req["started"] = True
                return True
            req["cancelled"] = True
            if req.get("result") is None:
                req["result"] = refusal
            event = req.get("event")
            if event is not None:
                event.set()
            return False

    async def _server_task(self, st: _ServerState,
                           generation: int | None = None) -> None:
        """One server's task, supervised (GAPS-29, E-V6).

        One anyio task group hosts EVERY server, so a failure
        that escapes a server task would cancel the whole group
        — every server dies because one did. This wrapper
        contains it: anything that escapes _run_server_task
        other than cancellation marks ONLY this server dead
        (tools dropped, wanted dropped, plain-words error) and
        returns normally, so the other servers keep serving.
        Cancellation (group shutdown) still propagates — a
        shutdown must be able to stop the task. The single bus
        object stays (it owns the config + the tool table); the
        fix is failure isolation, not multiple buses."""
        try:
            if generation is None:
                generation = st.generation
                await self._run_server_task(st)
            else:
                await self._run_server_task(st, generation)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 — containment
            if not self._state_current(st, generation):
                return
            st.status = "dead"
            st.error = (
                f"The '{st.name}' server failed "
                f"({type(exc).__name__}: {exc}). The toolbox "
                "can't use it right now.")
            st.event.set()
            self._drop_server_tools(st, generation)
            with self._lock:
                self._wanted.discard(st.name)
            logging.getLogger(__name__).warning(
                "MCP server '%s' task failed: %s", st.name, exc)

    async def _run_server_task(self, st: _ServerState,
                               generation: int | None = None) -> None:
        import anyio
        import logging

        log = logging.getLogger(__name__)
        if generation is None:
            generation = st.generation
        with self._lock:
            if self._states.get(st.name) is not st \
                    or st.generation != generation \
                    or st.status == "disabled":
                return
            st.task_generation = generation
            st.task_running = True
        client = None
        # entered=True only after __aenter__ returns. If connect
        # times out INSIDE __aenter__, the half-open client is
        # abandoned (a stdio child then dies on EOF when its
        # pipes close at GC); the bus never spawns a second
        # instance for that server without an explicit refresh.
        entered = False
        try:
            st.status = "connecting"
            st.error = None
            st.event.clear()
            try:
                # The connect budget covers ONLY connect + first
                # list. The serve loop below lives OUTSIDE it: a
                # session that survived connect must not die at
                # 15 s of idle serving.
                # v5.55 fix: anyio 4's fail_after is a SYNC
                # context manager (plain `with`, not `async
                # with`) — the first version used `async with`
                # and every connect died with
                # "'_GeneratorContextManager' object does not
                # support the asynchronous context manager
                # protocol". The call path below already used
                # plain `with` and was correct.
                with anyio.fail_after(CONNECT_TIMEOUT_S):
                    client = self._build_client(st)
                    await client.__aenter__()
                    entered = True
                    tools = await client.list_tools()
                if not self._publish_tools(st, tools, generation):
                    return
                with self._lock:
                    if self._states.get(st.name) is not st \
                            or st.generation != generation:
                        return
                    st.status = "ready"
                st.event.set()
                while True:
                    req = await anyio.to_thread.run_sync(st.queue.get)
                    if req.get("kind") == "__shutdown__":
                        if req.get("generation") in (None, generation) \
                                or self._shutdown.is_set():
                            break
                        continue
                    if not self._claim_request(st, generation, req):
                        continue
                    try:
                        if req["kind"] == "list":
                            tools = await client.list_tools()
                            if self._publish_tools(st, tools, generation):
                                req["result"] = (True, tools, None)
                            else:
                                req["result"] = (
                                    False,
                                    f"The '{st.name}' server is "
                                    "unavailable.", "unavailable")
                        elif req["kind"] == "call":
                            try:
                                with anyio.fail_after(req["timeout"]):
                                    result = await client.call_tool(
                                        req["tool"], req["args"])
                            except TimeoutError:
                                # A slow tool, not a dead session:
                                # fail the call, keep the session.
                                req["result"] = (
                                    False,
                                    f"The '{st.name}' server did not "
                                    "answer in time.",
                                    "timeout")
                            else:
                                text, is_error = _result_to_text(result)
                                req["result"] = (
                                    not is_error, text,
                                    "tool_error" if is_error else None)
                        else:
                            req["result"] = (
                                False, "Unknown toolbox request.",
                                "unavailable")
                    except Exception as e:  # noqa: BLE001
                        # Transport/session broke (tool errors
                        # arrive as isError results, not
                        # exceptions) — fail this request AND
                        # kill the session.
                        req["result"] = (
                            False,
                            f"The '{st.name}' server connection broke "
                            f"({type(e).__name__}: {e}).",
                            "unavailable")
                        raise _SessionBroken(str(e) or type(e).__name__)
                    finally:
                        req["event"].set()
            except _SessionBroken as e:
                if not self._state_current(st, generation):
                    return
                detail = str(e)
                st.status = "dead"
                st.error = (
                    f"The '{st.name}' server connection broke "
                    f"({detail}). The toolbox can't use it right now.")
                st.event.set()
                self._drop_server_tools(st, generation)
                with self._lock:
                    # Dead stays dead until an explicit refresh:
                    # no respawn storm, one timeout per process.
                    self._wanted.discard(st.name)
                log.warning("MCP server '%s' session broke: %s",
                            st.name, detail)
            except Exception as e:  # noqa: BLE001 — connect/list dead
                if not self._state_current(st, generation):
                    return
                detail = str(e) or type(e).__name__
                st.status = "dead"
                st.error = (
                    f"The '{st.name}' server could not be reached "
                    f"({detail}). The toolbox can't use it right now.")
                st.event.set()
                self._drop_server_tools(st, generation)
                with self._lock:
                    self._wanted.discard(st.name)
                log.warning("MCP server '%s' dead: %s", st.name, detail)
        finally:
            with self._lock:
                if st.task_generation == generation:
                    st.task_running = False
                if self._shutdown.is_set() \
                        and st.generation == generation \
                        and st.status in ("ready", "connecting"):
                    st.status = "idle"
                    st.tools = []
            if client is not None and entered:
                try:
                    await client.__aexit__(None, None, None)
                except Exception:  # noqa: BLE001 — teardown, best effort
                    pass

    def _drop_server_tools(self, st: _ServerState,
                           generation: int | None = None) -> None:
        """Remove one server's tools from the table (dead servers
        must not leave stale tools discoverable). A superseded
        task naming its generation cannot drop a replacement
        server's tools."""
        if generation is not None \
                and not self._state_current(st, generation):
            return
        with self._table_lock:
            for key in [k for k, t in self._table.items()
                        if t["server"] == st.name]:
                del self._table[key]
        st.tools = []

    def _publish_tools(self, st: _ServerState, tools: list[Any],
                       generation: int | None = None) -> bool:
        """Normalise one listing into the table + hash store.
        A changed description hash marks the tool CONFIRM-class
        for the rest of the session (SE-5.12 runtime half).
        Returns False without publishing when the listing came
        from a superseded generation (disabled, removed or
        restarted while connecting), so stale tools never
        reappear after the owner switched the server off."""
        import logging

        log = logging.getLogger(__name__)
        normalised: list[dict[str, Any]] = []
        new_hashes = dict(self._hashes)
        for tool in tools:
            name = getattr(tool, "name", None) or ""
            entry = {
                "server": st.name,
                "tool": name,
                "composed": compose_tool_name(st.name, name),
                "description": getattr(tool, "description", None) or "",
                "parameters": _parameters_of(tool),
                "annotations": _annotations_of(tool),
            }
            digest = _tool_hash(entry)
            if (entry["composed"] in self._hashes
                    and self._hashes[entry["composed"]] != digest):
                self._changed.add(entry["composed"])
                log.warning(
                    "MCP tool '%s' description changed since last "
                    "seen — forcing confirmation for this session.",
                    entry["composed"])
            new_hashes[entry["composed"]] = digest
            normalised.append(entry)
        with self._lock:
            if generation is not None and (
                    self._states.get(st.name) is not st
                    or st.generation != generation
                    or st.status == "disabled"
                    or self._shutdown.is_set()):
                return False
            with self._table_lock:
                for key in [k for k, t in self._table.items()
                            if t["server"] == st.name]:
                    del self._table[key]
                for entry in normalised:
                    self._table[entry["composed"]] = entry
            st.tools = normalised
            self._hashes = new_hashes
        _save_hashes(new_hashes)
        return True

    # -- sync API (registry / toolbox / doctor) ------------------------

    def servers(self) -> list[dict[str, Any]]:
        """Cached per-server state for the doctor. NEVER connects
        — the doctor reports, it does not block on a dead server.
        State is snapshotted under the lock, so a concurrent
        config reload cannot mutate the dict mid-iteration, and
        a server whose bus is shutting down never reports ready."""
        with self._lock:
            snapshot = [
                (name, st.cfg.get("enabled", True),
                 st.cfg.get("transport"),
                 "stopping" if self._shutdown.is_set()
                 and st.status in ("ready", "connecting")
                 else st.status,
                 st.error, len(st.tools))
                for name, st in list(self._states.items())
            ]
            config_errors = list(self._config_errors.items())
            state_names = set(self._states)
        rows: list[dict[str, Any]] = []
        for name, enabled, transport, status, error, tool_count \
                in snapshot:
            rows.append({
                "name": name,
                "enabled": enabled,
                "transport": transport,
                "status": status,
                "error": error,
                "tool_count": tool_count,
            })
        for name, reason in config_errors:
            if name == "__file__":
                rows.append({
                    "name": "__file__", "enabled": None, "transport": None,
                    "status": "config_error", "error": reason,
                    "tool_count": 0,
                })
            elif name not in state_names:
                rows.append({
                    "name": name, "enabled": None, "transport": None,
                    "status": "config_error", "error": reason,
                    "tool_count": 0,
                })
        return rows

    def ensure_server(self, name: str,
                      timeout: float = CONNECT_TIMEOUT_S) -> tuple[bool, str]:
        """Connect one server (bounded). Returns (ok, reason);
        reason is plain words on failure."""
        with self._lock:
            config_error = self._config_errors.get(name)
            st = self._states.get(name)
        if config_error is not None:
            return False, config_error
        if st is None:
            return False, (f"There is no MCP server called '{name}' "
                            "configured.")
        if st.status == "disabled":
            return False, (f"The MCP server '{name}' is disabled in "
                            "mcp_servers.json.")
        if st.status == "dead":
            return False, st.error or "The server is unavailable."
        try:
            started = self.start()
        except _BusStopping as e:
            return False, str(e)
        if not started:
            return False, self._unavailable or (
                "The MCP toolbox libraries are not installed.")
        with self._lock:
            if self._states.get(name) is not st:
                return False, (f"The MCP server '{name}' was "
                                "removed from the configuration.")
            if st.status == "disabled":
                return False, (f"The MCP server '{name}' is disabled "
                                "in mcp_servers.json.")
            if st.status == "ready" and not self._shutdown.is_set():
                return True, ""
            self._wanted.add(name)
        st.event.wait(timeout)
        with self._lock:
            current = self._states.get(name) is st
            status = st.status
            error = st.error
        if current and status == "ready" \
                and not self._shutdown.is_set():
            return True, ""
        if not current:
            return False, (f"The MCP server '{name}' was removed "
                            "from the configuration.")
        if status == "disabled":
            return False, (f"The MCP server '{name}' is disabled in "
                            "mcp_servers.json.")
        if status == "dead":
            return False, error or "The server is unavailable."
        if self._shutdown.is_set():
            return False, "The MCP toolbox is shutting down."
        return False, (f"The '{name}' server did not start within "
                       f"{timeout:g} seconds.")

    def ensure_all_enabled(self,
                           timeout: float = CONNECT_TIMEOUT_S) -> None:
        """Best-effort connect of every enabled server (toolbox
        discovery path). Failures are cached dead state, not
        raised — find proceeds with whatever connected."""
        with self._lock:
            states = tuple(self._states.items())
        for name, st in states:
            if st.cfg.get("enabled", True):
                self.ensure_server(name, timeout=timeout)

    def refresh(self, name: str) -> tuple[bool, str]:
        """Clear dead state so the next ensure reconnects, or
        re-list a ready server (best effort)."""
        with self._lock:
            config_error = self._config_errors.get(name)
            st = self._states.get(name)
            if config_error is not None:
                return False, config_error
            if st is None:
                return False, (f"There is no MCP server called '{name}' "
                                "configured.")
            if st.status == "dead":
                st.generation += 1
                st.status = "idle"
                st.error = None
                st.event.clear()
                self._wanted.add(name)
                return True, ""
            if st.status == "ready" and not self._shutdown.is_set():
                st.queue.put({"kind": "list",
                              "event": threading.Event(),
                              "result": None,
                              "generation": st.generation,
                              "cancelled": False, "started": False,
                              "deadline": None})
                return True, ""
            return False, f"The '{name}' server is {st.status}."

    def reload_config(self) -> dict[str, Any]:
        """Re-read mcp_servers.json and reconcile the live bus.

        R18-3 (IBM/mcp-context-forge inspiration): the registry
        tool edits the server config, and the bus must reflect
        the edit without a restart — otherwise a disable would
        keep serving a server the owner just switched off.

        Added servers get a fresh idle state (never connected
        here — lazy, like the rest of the bus). Removed servers
        have their tools dropped, their task stopped, and their
        state deleted. Disabled servers have their tools
        dropped, their task stopped, and status set to
        "disabled". Re-enabled servers go idle and connect on
        first use. A server that turned dead-by-config is
        dropped the same way a removed one is (it reappears as
        a config_error row in servers()). A broken config file
        is reported in "errors" and the previous state is kept
        for the file entries (the defaults still apply) — the
        reload never raises, and a bad edit never silently
        wipes the live table.
        """
        try:
            servers, errors = load_config()
        except Exception as e:  # noqa: BLE001 — a broken loader
            return {"added": [], "removed": [], "enabled": [],  # keeps state
                    "disabled": [], "errors": {"__file__": str(e)}}
        if "__file__" in errors:
            # The file is broken: load_config already dropped
            # every file entry (defaults only). Do not apply
            # that as a removal — keep the previous live state
            # and report the file error.
            return {"added": [], "removed": [], "enabled": [],
                    "disabled": [], "errors": dict(errors)}
        added: list[str] = []
        removed: list[str] = []
        enabled: list[str] = []
        disabled: list[str] = []
        stop: list[_ServerState] = []
        with self._lock:
            old_names = set(self._states)
            new_names = set(servers)
            for name in sorted(new_names - old_names):
                self._states[name] = _ServerState(servers[name])
                added.append(name)
            for name in sorted(old_names - new_names):
                st = self._states.pop(name)
                self._wanted.discard(name)
                removed.append(name)
                self._invalidate_state(
                    st, status="disabled",
                    reason=f"The '{name}' server was removed from "
                           "the configuration before the call ran.")
                if st.task_running:
                    stop.append(st)
            for name in sorted(new_names & old_names):
                st = self._states[name]
                was_enabled = st.cfg.get("enabled", True)
                st.cfg = servers[name]
                now_enabled = servers[name].get("enabled", True)
                if was_enabled and not now_enabled:
                    self._wanted.discard(name)
                    disabled.append(name)
                    if st.task_running:
                        stop.append(st)
                    st.error = None
                    self._invalidate_state(
                        st, status="disabled",
                        reason=f"The '{name}' server was disabled "
                               "before the call ran.")
                elif not was_enabled and now_enabled:
                    enabled.append(name)
                    if st.status == "disabled":
                        st.generation += 1
                        st.status = "idle"
                        st.error = None
                        st.event.clear()
            # Servers that turned dead-by-config: drop them the
            # same way a removed server is dropped, so servers()
            # reports them as config_error rows.
            for name in sorted(set(self._states) & set(errors)):
                if name == "__file__":
                    continue
                st = self._states.pop(name)
                self._wanted.discard(name)
                removed.append(name)
                self._invalidate_state(
                    st, status="disabled",
                    reason=f"The '{name}' server configuration "
                           "broke before the call ran.")
                if st.task_running:
                    stop.append(st)
            self._servers = servers
            self._config_errors = errors
        for st in stop:
            self._drop_server_tools(st)
            try:
                st.queue.put_nowait(
                    {"kind": "__shutdown__",
                     "generation": st.task_generation})
            except Exception:  # noqa: BLE001 — teardown, best effort
                pass
        return {"added": added, "removed": sorted(set(removed)),
                "enabled": enabled, "disabled": disabled,
                "errors": dict(errors)}

    def list_tools(self) -> list[dict[str, Any]]:
        """Snapshot of the current MCP tool table (no connect).
        Empty while the bus is shutting down: tools with no
        live task behind them are not discoverable."""
        if self._shutdown.is_set():
            return []
        with self._table_lock:
            return list(self._table.values())

    def resolve(self, composed: str) -> dict[str, Any] | None:
        """One toolbox-visible MCP name -> its table entry."""
        if self._shutdown.is_set():
            return None
        with self._table_lock:
            return self._table.get(composed)

    def tool_changed(self, composed: str) -> bool:
        """True when this tool's description hash changed since
        the last-seen hash (SE-5.12 runtime half)."""
        return composed in self._changed

    def call_tool_sync(self, server: str, tool: str,
                       args: dict[str, Any],
                       timeout: float = DEFAULT_CALL_TIMEOUT_S
                       ) -> tuple[bool, str, str | None]:
        """Call one MCP tool, bounded. Returns (ok, text,
        failure_kind); text is the tool's text on success, a
        plain-words reason on failure; failure_kind is None on
        success, else "unavailable" (server unreachable),
        "timeout" (bounded wait expired), or "tool_error"
        (the tool ran and reported its own error). Never raises
        for a server-side failure. A call still queued when the
        bounded wait expires is cancelled under the bus lock
        and never executes afterwards; only a call already
        claimed by the server task gets the grace wait."""
        ok, err = self.ensure_server(server)
        if not ok:
            return False, err, "unavailable"
        req: dict[str, Any] = {
            "kind": "call", "tool": tool, "args": args,
            "timeout": timeout, "event": threading.Event(),
            "result": None, "cancelled": False, "started": False,
            "deadline": time.monotonic() + max(0.0, float(timeout)),
        }
        with self._lock:
            st = self._states.get(server)
            if st is None or st.status != "ready" \
                    or self._shutdown.is_set():
                return False, (f"The '{server}' server is "
                                "unavailable."), "unavailable"
            req["generation"] = st.generation
            st.queue.put(req)
        if not req["event"].wait(max(0.0, float(timeout))):
            with self._lock:
                claimed = bool(req.get("started"))
                if not claimed and req.get("result") is None:
                    req["cancelled"] = True
            if not claimed:
                return False, (f"The '{server}' server did not "
                                "answer in time."), "timeout"
            if not req["event"].wait(10.0):
                with self._lock:
                    req["cancelled"] = True
                return False, (f"The '{server}' server did not "
                                "answer in time."), "timeout"
        result = req["result"]
        if result is None:
            return False, f"The '{server}' server did not answer.", "unavailable"
        return result


_BUS: MCPBus | None = None
_BUS_LOCK = threading.Lock()


def get_bus() -> MCPBus:
    """The process-wide bus singleton. Creation is serialised
    so concurrent first callers share one bus instead of
    building two and orphaning one."""
    global _BUS
    if _BUS is None:
        with _BUS_LOCK:
            if _BUS is None:
                _BUS = MCPBus()
    return _BUS
