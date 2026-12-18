"""Home Assistant client (R7-9 homeassistantpy pattern) — DORMANT BY DEFAULT.

VYUK's own stdlib-only REST + WebSocket client for a Home Assistant hub
the owner already runs. The PATTERN is taken from rteoo/homeassistantpy
(MIT, ~38 KB wheel, stdlib-only, actions disabled behind an exact
allowlist); no code is vendored and no package is installed — the
upstream repo is single-author, 0 stars, very young ("promising, not
proven"), so it was read first and the design was re-derived here.

DORMANCY + D10 (owner ruling 2026-11-04: home devices visible but
honest, "nothing connected yet", until first device):
- No module-level client, no auto-discovery, no network call on import
  or on boot. A client exists only when explicitly constructed with
  a LAN endpoint + long-lived access token.
- No funnel tools: PERMISSION_TOOL_MAP["home_devices"] is empty by
  D10 honest-empty. This module is a Python-level API + a doctor
  check; it never becomes a voice-callable device tool.
  (Phase 16, 16a, supersedes this bullet: three funnel tools now
  exist — home_list / home_state (reads) + home_control (T2,
  bound to home_devices, HM-1 gate + read-back verify). Dormancy
  is intact: no client without a configured hub, no network on
  boot, empty allowlist by default. The permission grant itself
  stays Settings-only, never by voice.)
- Every service call passes through the HM-1 gate FIRST
  (reach.build_assist_request: strict LAN host + Assist-exposed +
  per-room allowlist + HM1_ALLOWED_ACTIONS). The default scope has
  an EMPTY allowlist, so with no scope supplied nothing is
  authorized — deny-by-default, not a bug.
- Reads (states / services / areas / devices) need a configured
  client; they change nothing. Writes are limited to the HM-1 action
  set (turn_on / turn_off / toggle). set_state, delete_state and
  fire_event are NOT exposed — outside the allowed action set.
- The token is never logged and never appears in repr. There is no
  token storage in this module. The Settings surface stores it via
  core/home_assistant_config.py and the protected secrets store.
- HTTPS uses normal certificate verification, never silently
  disabled, and is allowed to a hub outside the home network.
  Plain HTTP is allowed only to a private/LAN address, with a
  plain warning at setup that the hub token then travels
  unencrypted on that network. The token is never sent over HTTP
  to a non-private address. Service calls still pass the HM-1
  gate, which is LAN-only, so an off-LAN hub reads but does not
  take commands.
- Areas, devices and entities come from the WebSocket registries
  (config/area_registry/list, config/device_registry/list,
  config/entity_registry/list). Home Assistant has no REST
  endpoints for them.

Provenance: the upstream client's REST shape (Bearer auth over
http.client, bounded reads, JSON constant rejection) and its agent
allowlist shape (actions disabled by default, explicit tool-name
allowlist) were read at /tmp/ha_upstream (client.py, transport.py,
agent.py, websocket_transport.py) and re-implemented here in VYUK's
own code, adapted to the HM-1 gate. The upstream CLI, conversation
tools were NOT taken; the registry commands are Home Assistant's
own documented WebSocket API.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import socket
import struct
import time
import urllib.parse
from dataclasses import dataclass, field

from . import reach
from .plain_errors import plain_error_text

# Response bodies larger than this are refused, not buffered.
MAX_BODY_BYTES = 10 * 1024 * 1024
# A single WebSocket frame larger than this is refused.
MAX_FRAME_BYTES = 1024 * 1024
DEFAULT_PORT = 443
DEFAULT_HTTP_PORT = 8123
PLAIN_HTTP_WARNING = (
    "Plain HTTP on your home network: the hub token travels "
    "unencrypted on that network, so anything else on the network "
    "could read it. HTTPS is required for any hub outside your "
    "home network.")


def plain_http_warning(endpoint_or_scheme) -> str:
    value = str(endpoint_or_scheme or "").strip().lower()
    if value == "http" or value.startswith("http://"):
        return PLAIN_HTTP_WARNING
    return ""


def _certificate_error(host: str) -> "HomeAssistantError":
    return HomeAssistantError(
        "config",
        "the hub's HTTPS certificate could not be verified - it may "
        "be self-signed, and VYUK will not ignore certificate "
        "errors. Use a certificate this computer trusts, or use "
        "plain HTTP on your home network instead (for example "
        "http://%s:8123), knowing the token then travels "
        "unencrypted on that network." % host)


def _assert_token_transport_allowed(config) -> None:
    scheme = str(getattr(config, "scheme", "") or "").lower()
    if scheme == "https":
        return
    if scheme == "http":
        if reach.is_lan_target(config.host).ok:
            return
        raise HomeAssistantError(
            "config",
            "plain HTTP is refused outside your home network: the "
            "hub token would travel unencrypted, so HTTPS is "
            "required there.")
    raise HomeAssistantError(
        "config", "Home Assistant address must start with http:// "
        "or https://")


def _pinned_lan_socket(config, timeout):
    outcome = reach.is_lan_target(config.host)
    if not outcome.ok:
        raise HomeAssistantError(
            "config",
            "plain HTTP is refused outside your home "
            "network: the hub token would travel "
            "unencrypted, so HTTPS is required there.")
    return _pinned_socket(
        outcome.detail.get("addresses") or [], config, timeout)


def _resolved_addresses(config):
    try:
        infos = socket.getaddrinfo(
            config.host, config.effective_port,
            type=socket.SOCK_STREAM)
    except OSError as exc:
        raise HomeAssistantError(
            "transport",
            "hub host could not be resolved: %s" % exc) from exc
    addresses = []
    for info in infos:
        text = str(info[4][0])
        if text not in addresses:
            addresses.append(text)
    return addresses


def _pinned_socket(addresses, config, timeout):
    last_error = None
    for address in addresses:
        try:
            return socket.create_connection(
                (address, config.effective_port), timeout=timeout)
        except OSError as exc:
            last_error = exc
    if last_error is not None:
        raise last_error
    raise HomeAssistantError(
        "config", "Home Assistant hostname resolved to no address")


class HomeAssistantError(Exception):
    """A Home Assistant client failure. ``kind`` names the class:

    config — bad host / token / port (refused before any network call)
    refused — the HM-1 gate refused the call (LAN / scope / action)
    auth — the hub rejected the token (401/403, or auth_invalid)
    not_found — the hub has no such entity / endpoint (404)
    timeout — connect / read timed out
    transport — socket / HTTP / WebSocket protocol failure
    server — the hub answered with an error status or bad JSON
    """

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail


def _reject_json_constant(_value: str) -> None:
    # NaN / Infinity are not JSON; a hub answering with them is a
    # protocol violation, not a value to smuggle into VYUK.
    raise ValueError("non-JSON constant in response")


def _parse_json(body: bytes, what: str) -> object:
    def _finite_float(text: str) -> float:
        value = float(text)
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("non-finite number in response")
        return value

    try:
        return json.loads(body.decode("utf-8"),
                          parse_constant=_reject_json_constant,
                          parse_float=_finite_float)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise HomeAssistantError("server", f"{what}: unparseable JSON ({exc})") from exc


def _clean_text(value, cap: int = 120) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(
        "".join(ch if ch.isprintable() else " "
                for ch in value).split())
    if len(text) > cap:
        text = text[:cap - 3].rstrip() + "..."
    return text


def _state_text(value) -> str:
    return _clean_text(value, 64) or "unknown"


def _valid_entity_id(entity_id) -> bool:
    if not isinstance(entity_id, str):
        return False
    domain, dot, name = entity_id.partition(".")
    return bool(dot and domain and name
                and not any(ch.isspace() or ch in "/\\?#"
                            for ch in entity_id))


@dataclass
class HomeAssistantConfig:
    """Connection settings for one Home Assistant instance.

    ``host`` is given either bare or as an http:// or https://
    endpoint with an optional port. Plain HTTP requires a strict
    LAN target (HM-1: RFC1918 + loopback + link-local;
    unresolvable or public hosts refuse fail-closed); HTTPS is
    allowed off-LAN with normal certificate and hostname
    verification. ``token`` is a long-lived access token, supplied
    explicitly by the owner - never read from the environment,
    never logged, never stored by this module. Plain HTTP is
    allowed only because the host is on the home network, and
    ``warning`` then carries the plain-words warning setup must
    show.
    """

    host: str
    token: str
    port: int | None = None
    scheme: str = "https"
    timeout: float = 10.0

    def __post_init__(self) -> None:
        scheme = str(self.scheme or "").strip().lower()
        if scheme not in ("http", "https"):
            raise HomeAssistantError(
                "config", "Home Assistant address must start with "
                "http:// or https://")
        self.scheme = scheme
        endpoint = str(self.host or "").strip()
        if "://" in endpoint:
            try:
                parsed = urllib.parse.urlsplit(endpoint)
                endpoint_port = parsed.port
            except ValueError as exc:
                raise HomeAssistantError(
                    "config", f"invalid hub endpoint: {exc}") from exc
            if parsed.scheme.lower() not in ("http", "https"):
                raise HomeAssistantError(
                    "config", "Home Assistant address must start "
                    "with http:// or https://")
            if parsed.username is not None or parsed.password is not None:
                raise HomeAssistantError(
                    "config", "credentials must not be embedded in the endpoint")
            if (not parsed.hostname or parsed.path not in ("", "/")
                    or parsed.query or parsed.fragment):
                raise HomeAssistantError(
                    "config", "use a hub host and optional port, without a path")
            if (self.port is not None and endpoint_port is not None
                    and self.port != endpoint_port):
                raise HomeAssistantError(
                    "config", "endpoint port conflicts with the configured port")
            self.scheme = parsed.scheme.lower()
            self.host = parsed.hostname
            if self.port is None:
                self.port = endpoint_port
        else:
            if any(ch in endpoint for ch in "/@\\?# \t\r\n"):
                raise HomeAssistantError(
                    "config", "use a hub host and optional port, without a path")
            self.host = endpoint
        if self.port is not None and (
                isinstance(self.port, bool)
                or not isinstance(self.port, int)
                or not (1 <= self.port <= 65535)):
            raise HomeAssistantError("config", f"port out of range: {self.port!r}")
        if not self.host:
            raise HomeAssistantError("config", "a hub host is required (empty host refused)")
        if (not isinstance(self.token, str) or not self.token.strip()
                or len(self.token) > 4096
                or any(ch.isspace() or not ch.isprintable()
                       for ch in self.token)):
            raise HomeAssistantError("config", "a long-lived access token is required (empty token refused)")
        if (isinstance(self.timeout, bool)
                or not isinstance(self.timeout, (int, float))
                or self.timeout != self.timeout
                or self.timeout in (float("inf"), float("-inf"))
                or self.timeout <= 0 or self.timeout > 120):
            raise HomeAssistantError("config", f"timeout must be positive, got {self.timeout!r}")
        if self.scheme == "http" and not reach.is_lan_target(self.host).ok:
            raise HomeAssistantError(
                "config",
                "plain HTTP is refused outside your home "
                "network: the hub token would travel "
                "unencrypted, so HTTPS is required there.")

    @property
    def warning(self) -> str:
        return plain_http_warning(self.scheme)

    @property
    def effective_port(self) -> int:
        if self.port is not None:
            return self.port
        return 443 if self.scheme == "https" else DEFAULT_HTTP_PORT

    @property
    def base_url(self) -> str:
        return f"{self.scheme}://{self.authority}"

    @property
    def authority(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.effective_port}"

    def __repr__(self) -> str:
        return (f"HomeAssistantConfig(host={self.host!r}, port={self.effective_port}, "
                f"scheme={self.scheme!r}, token=<redacted>)")


class HomeAssistantClient:
    """A small, synchronous Home Assistant REST client.

    Dormant by construction: constructing a client opens NO connection
    and performs NO network call. Every method opens one short-lived
    connection and closes it. Service calls pass the HM-1 gate first
    and refuse before any network call when the gate refuses.
    """

    def __init__(self, config: HomeAssistantConfig,
                 scope: reach.HomeAssistantScope | None = None) -> None:
        self._config = config
        # Default scope: empty allowlist — nothing authorized until
        # the caller supplies a scope that names entities.
        self._scope = scope if scope is not None else reach.default_home_scope()

    @property
    def scope(self) -> reach.HomeAssistantScope:
        """The HM-1 scope this client enforces (Phase 16, 16a:
        the resolver reads the allowlist from here)."""
        return self._scope

    def __repr__(self) -> str:
        return f"HomeAssistantClient({self._config!r}, scope_allowlist={len(self._scope.allowlist)})"

    # -- transport ------------------------------------------------------

    def _connection(self) -> http.client.HTTPConnection:
        cfg = self._config
        _assert_token_transport_allowed(cfg)
        if cfg.scheme == "https":
            import ssl
            ctx = ssl.create_default_context()
            conn = http.client.HTTPSConnection(
                cfg.host, cfg.effective_port,
                timeout=cfg.timeout, context=ctx)
            raw = _pinned_socket(
                _resolved_addresses(cfg), cfg, cfg.timeout)
            try:
                conn.sock = ctx.wrap_socket(
                    raw, server_hostname=cfg.host)
            except Exception:
                raw.close()
                raise
            return conn
        conn = http.client.HTTPConnection(
            cfg.host, cfg.effective_port, timeout=cfg.timeout)
        conn.sock = _pinned_lan_socket(cfg, cfg.timeout)
        return conn

    def _request(self, method: str, path: str, data: object = None) -> object:
        cfg = self._config
        body: bytes | None = None
        headers = {"Authorization": f"Bearer {cfg.token}",
                   "Accept": "application/json"}
        if data is not None:
            try:
                body = json.dumps(data, allow_nan=False).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise HomeAssistantError(
                    "config",
                    "the request data could not be encoded as JSON "
                    "(%s)" % plain_error_text(exc)) from exc
            headers["Content-Type"] = "application/json"
        conn = None
        try:
            conn = self._connection()
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = self._read_bounded(resp)
            from . import record_family as _rf

            _rf.record_egress_quiet(
                "home-assistant", "home-command",
                purpose="to talk to your home hub")
            if resp.status in (401, 403):
                raise HomeAssistantError("auth", f"{method} {path}: hub rejected the token (HTTP {resp.status})")
            if resp.status == 404:
                raise HomeAssistantError("not_found", f"{method} {path}: no such entity/endpoint (HTTP 404)")
            if resp.status >= 400:
                raise HomeAssistantError("server",
                                         f"{method} {path}: hub error HTTP {resp.status}: {raw[:200]!r}")
            if resp.status < 200 or resp.status >= 300:
                raise HomeAssistantError(
                    "server",
                    f"{method} {path}: hub answered HTTP {resp.status} "
                    "instead of the data asked for; redirects are not "
                    "followed with the token")
            if not raw:
                return {}
            return _parse_json(raw, f"{method} {path}")
        except HomeAssistantError:
            raise
        except socket.timeout as exc:
            raise HomeAssistantError("timeout", f"{method} {path}: timed out ({exc})") from exc
        except Exception as exc:
            import ssl
            if isinstance(exc, ssl.SSLCertVerificationError):
                raise _certificate_error(cfg.host) from exc
            if not isinstance(exc, (OSError, http.client.HTTPException)):
                raise
            raise HomeAssistantError("transport", f"{method} {path}: {type(exc).__name__}: {exc}") from exc
        finally:
            if conn is not None:
                conn.close()

    @staticmethod
    def _read_bounded(resp: http.client.HTTPResponse) -> bytes:
        # Read in chunks and refuse a body over the cap instead of
        # buffering an unbounded response into memory.
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_BODY_BYTES:
                raise HomeAssistantError("server", f"response over {MAX_BODY_BYTES} B refused")
            chunks.append(chunk)
        return b"".join(chunks)

    # -- reads (change nothing) ------------------------------------------

    def health(self) -> dict:
        """Return the API health message (GET /api/)."""
        value = self._request("GET", "/api/")
        if not isinstance(value, dict):
            raise HomeAssistantError("server", f"health: expected an object, got {type(value).__name__}")
        return value

    def get_config(self) -> dict:
        """Return the hub configuration (GET /api/config)."""
        value = self._request("GET", "/api/config")
        if not isinstance(value, dict):
            raise HomeAssistantError("server", f"get_config: expected an object, got {type(value).__name__}")
        return value

    def get_states(self, *, domain: str | None = None) -> list[dict]:
        """Return entity states (GET /api/states), optionally filtered
        to one domain client-side (the API has no domain filter)."""
        if domain is not None and not isinstance(domain, str):
            raise HomeAssistantError(
                "config", f"domain must be text, got {domain!r}")
        value = self._request("GET", "/api/states")
        if not isinstance(value, list):
            raise HomeAssistantError("server", f"get_states: expected a list, got {type(value).__name__}")
        states = [s for s in value if isinstance(s, dict)]
        if domain is not None:
            states = [s for s in states
                      if str(s.get("entity_id") or "").split(".", 1)[0] == domain]
        return states

    def get_state(self, entity_id: str) -> dict:
        """Return one entity's state (GET /api/states/<entity_id>)."""
        if not _valid_entity_id(entity_id):
            raise HomeAssistantError("config", f"entity_id must be domain.name, got {entity_id!r}")
        value = self._request("GET", f"/api/states/{urllib.parse.quote(entity_id, safe='')}")
        if not isinstance(value, dict):
            raise HomeAssistantError("server", f"get_state: expected an object, got {type(value).__name__}")
        return value

    def get_services(self) -> list[dict]:
        """Return the service catalogue (GET /api/services)."""
        value = self._request("GET", "/api/services")
        if not isinstance(value, list):
            raise HomeAssistantError("server", f"get_services: expected a list, got {type(value).__name__}")
        return [s for s in value if isinstance(s, dict)]

    def _registry_lists(self, commands) -> dict:
        ws = HomeAssistantWebSocket(self._config)
        try:
            ws.connect()
            from . import record_family as _rf

            _rf.record_egress_quiet(
                "home-assistant", "home-command",
                purpose="to read your home hub lists")
            out = {}
            for key, command in commands:
                value = ws.command(command)
                if not isinstance(value, list):
                    raise HomeAssistantError(
                        "server",
                        f"{command}: expected a list, got "
                        f"{type(value).__name__}")
                out[key] = [row for row in value
                            if isinstance(row, dict)]
            return out
        finally:
            ws.close()

    @staticmethod
    def _enrich_devices(devices, entities) -> list[dict]:
        by_device = {}
        for entity in entities:
            device_id = str(entity.get("device_id") or "")
            entity_id = str(entity.get("entity_id") or "")
            if device_id and entity_id:
                by_device.setdefault(device_id, []).append(entity_id)
        enriched = []
        for device in devices:
            row = dict(device)
            row["entities"] = sorted(set(
                by_device.get(str(device.get("id") or ""), [])))
            name = _clean_text(device.get("name_by_user")) or \
                _clean_text(device.get("name"))
            if name:
                row["name"] = name
            elif "name" in row:
                row["name"] = ""
            enriched.append(row)
        return enriched

    def get_areas(self) -> list[dict]:
        """Return areas from the WebSocket area registry
        (config/area_registry/list). Home Assistant has no REST
        endpoint for areas."""
        return self._registry_lists(
            (("areas", "config/area_registry/list"),))["areas"]

    def get_entities(self) -> list[dict]:
        """Return entities from the WebSocket entity registry
        (config/entity_registry/list)."""
        return self._registry_lists(
            (("entities", "config/entity_registry/list"),))["entities"]

    def get_devices(self) -> list[dict]:
        """Return devices from the WebSocket device registry
        (config/device_registry/list), each enriched with the
        entity ids the entity registry links to it. Home
        Assistant has no REST endpoint for devices."""
        lists = self._registry_lists((
            ("devices", "config/device_registry/list"),
            ("entities", "config/entity_registry/list")))
        return self._enrich_devices(lists["devices"],
                                    lists["entities"])

    def get_registry(self) -> dict:
        """Return {"areas", "devices", "entities"} from the three
        WebSocket registries over one connection. Devices are
        enriched as in get_devices."""
        lists = self._registry_lists((
            ("areas", "config/area_registry/list"),
            ("devices", "config/device_registry/list"),
            ("entities", "config/entity_registry/list")))
        return {
            "areas": lists["areas"],
            "devices": self._enrich_devices(lists["devices"],
                                            lists["entities"]),
            "entities": lists["entities"],
        }

    # -- actions (HM-1 gate first, always) -------------------------------

    def call_service(self, domain: str, service: str, entity_id: str,
                     data: dict | None = None) -> list[dict]:
        """Call a service on one entity (POST /api/services/<domain>/<service>).

        The HM-1 gate runs FIRST: the host must be LAN, the entity
        must be Assist-exposed AND on the scope's per-room allowlist,
        and the service must be in HM1_ALLOWED_ACTIONS
        (turn_on / turn_off / toggle). A refused gate raises
        HomeAssistantError(kind="refused") BEFORE any network call —
        no HTTP request is made. The domain must match the entity's
        domain (light.xxx is called on domain "light", never "switch").
        """
        if not _valid_entity_id(entity_id):
            raise HomeAssistantError("config", f"entity_id must be domain.name, got {entity_id!r}")
        entity_domain = entity_id.split(".", 1)[0]
        if entity_domain != domain:
            raise HomeAssistantError("refused",
                                     f"domain {domain!r} does not match entity {entity_id!r} "
                                     f"(entity domain is {entity_domain!r})")
        gate = reach.build_assist_request(self._scope, self._config.host, entity_id, service)
        if not gate.ok:
            raise HomeAssistantError("refused", f"HM-1 gate refused: {gate.detail}")
        if data is not None and not isinstance(data, dict):
            raise HomeAssistantError("config", "service data must be an object")
        if data:
            target_keys = {"device_id", "area_id", "floor_id",
                           "label_id", "target"} & set(data)
            if target_keys:
                raise HomeAssistantError(
                    "refused",
                    "service data named a target selector (%s) "
                    "beyond the one entity the HM-1 gate "
                    "authorized; refusing"
                    % ", ".join(sorted(target_keys)))
            if "entity_id" in data and data["entity_id"] != entity_id:
                raise HomeAssistantError(
                    "refused",
                    "service data named a different entity than the one "
                    "the HM-1 gate authorized; refusing")
            if not all(isinstance(key, str) for key in data):
                raise HomeAssistantError(
                    "config", "service data keys must be text")
            try:
                encoded = json.dumps(data, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise HomeAssistantError(
                    "config",
                    "service data could not be encoded as JSON "
                    "(%s)" % plain_error_text(exc)) from exc
            if len(encoded) > 65536:
                raise HomeAssistantError(
                    "config", "service data is too large; refusing")
        payload: dict = {"entity_id": entity_id}
        if data:
            payload.update(data)
            payload["entity_id"] = entity_id
        value = self._request("POST", f"/api/services/{domain}/{service}", data=payload)
        if not isinstance(value, list):
            raise HomeAssistantError("server", f"call_service: expected a list, got {type(value).__name__}")
        return [s for s in value if isinstance(s, dict)]


class HomeAssistantWebSocket:
    """A minimal Home Assistant WebSocket session (stdlib only).

    Auth + subscribe_events + receive. No background thread, no
    auto-reconnect, no buffering beyond one frame: the caller drives
    receive() and decides what to do with each event. Dormant until
    connect() is called explicitly.
    """

    def __init__(self, config: HomeAssistantConfig) -> None:
        self._config = config
        self._sock: socket.socket | None = None
        self._buf = b""
        self._next_id = 1

    def __repr__(self) -> str:
        return f"HomeAssistantWebSocket({self._config!r}, connected={self._sock is not None})"

    # -- connection ------------------------------------------------------

    def connect(self, timeout: float | None = None) -> "HomeAssistantWebSocket":
        """Open the WebSocket and authenticate. Raises
        HomeAssistantError on handshake failure or auth_invalid."""
        cfg = self._config
        _assert_token_transport_allowed(cfg)
        deadline = timeout if timeout is not None else cfg.timeout
        try:
            if cfg.scheme == "http":
                raw = _pinned_lan_socket(cfg, deadline)
            else:
                raw = _pinned_socket(
                    _resolved_addresses(cfg), cfg, deadline)
        except HomeAssistantError:
            raise
        except socket.timeout as exc:
            raise HomeAssistantError("timeout", f"WebSocket connect timed out ({exc})") from exc
        except OSError as exc:
            raise HomeAssistantError("transport", f"WebSocket connect failed: {exc}") from exc
        if cfg.scheme == "https":
            import ssl
            ctx = ssl.create_default_context()
            try:
                raw = ctx.wrap_socket(raw, server_hostname=cfg.host)
            except ssl.SSLCertVerificationError as exc:
                raw.close()
                raise _certificate_error(cfg.host) from exc
            except ssl.SSLError as exc:
                raw.close()
                raise HomeAssistantError("transport", f"WebSocket TLS failed: {exc}") from exc
            except OSError as exc:
                raw.close()
                raise HomeAssistantError(
                    "transport",
                    f"WebSocket TLS failed: {plain_error_text(exc)}") from exc
        self._sock = raw
        self._sock.settimeout(deadline)
        try:
            self._handshake(deadline)
            self._authenticate(deadline)
        except BaseException:
            self.close()
            raise
        return self

    def _handshake(self, deadline: float) -> None:
        assert self._sock is not None
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET /api/websocket HTTP/1.1\r\n"
            f"Host: {self._config.authority}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        self._sock.sendall(request)
        head = self._read_until(b"\r\n\r\n", deadline)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise HomeAssistantError("transport", f"WebSocket handshake refused: {head[:200]!r}")
        accept = hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        expected = base64.b64encode(accept)
        if b"Sec-WebSocket-Accept: " + expected not in head:
            raise HomeAssistantError("transport", "WebSocket handshake: bad Sec-WebSocket-Accept")

    def _authenticate(self, deadline: float) -> None:
        first = self.receive(deadline)
        if first.get("type") == "auth_invalid":
            raise HomeAssistantError("auth", f"hub rejected the token: {first.get('message', '')}")
        if first.get("type") != "auth_required":
            raise HomeAssistantError("server", f"unexpected auth reply: {first.get('type')!r}")
        self._send({"type": "auth", "access_token": self._config.token}, deadline)
        msg = self.receive(deadline)
        if msg.get("type") == "auth_invalid":
            raise HomeAssistantError("auth", f"hub rejected the token: {msg.get('message', '')}")
        if msg.get("type") != "auth_ok":
            raise HomeAssistantError("server", f"unexpected auth reply: {msg.get('type')!r}")

    # -- frames ----------------------------------------------------------

    def _read_until(self, marker: bytes, deadline: float) -> bytes:
        assert self._sock is not None
        self._sock.settimeout(deadline)
        while marker not in self._buf:
            try:
                chunk = self._sock.recv(4096)
            except socket.timeout as exc:
                raise HomeAssistantError("timeout", "WebSocket read timed out") from exc
            except OSError as exc:
                raise HomeAssistantError("transport", f"WebSocket read failed: {exc}") from exc
            if not chunk:
                raise HomeAssistantError("transport", "WebSocket closed by the hub")
            self._buf += chunk
            if len(self._buf) > MAX_FRAME_BYTES + 4096:
                raise HomeAssistantError("transport", "WebSocket handshake over size cap")
        head, self._buf = self._buf.split(marker, 1)
        return head + marker

    def _read_exact(self, size: int, deadline: float) -> bytes:
        assert self._sock is not None
        self._sock.settimeout(deadline)
        while len(self._buf) < size:
            try:
                chunk = self._sock.recv(min(65536, size - len(self._buf)))
            except socket.timeout as exc:
                raise HomeAssistantError("timeout", "WebSocket read timed out") from exc
            except OSError as exc:
                raise HomeAssistantError("transport", f"WebSocket read failed: {exc}") from exc
            if not chunk:
                raise HomeAssistantError("transport", "WebSocket closed by the hub")
            self._buf += chunk
        out, self._buf = self._buf[:size], self._buf[size:]
        return out

    def _read_frame(self, deadline: float) -> tuple[int, bytes]:
        head = self._read_exact(2, deadline)
        fin = head[0] & 0x80
        opcode = head[0] & 0x0F
        masked = head[1] & 0x80
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack(">H", self._read_exact(2, deadline))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._read_exact(8, deadline))[0]
        if length > MAX_FRAME_BYTES:
            raise HomeAssistantError("transport", f"WebSocket frame over {MAX_FRAME_BYTES} B refused")
        if masked:
            mask = self._read_exact(4, deadline)
        else:
            mask = b""
        payload = self._read_exact(length, deadline)
        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if not fin:
            raise HomeAssistantError("transport", "fragmented WebSocket frames are not supported")
        return opcode, payload

    def _send_frame(self, opcode: int, payload: bytes, deadline: float) -> None:
        assert self._sock is not None
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        head = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            head.append(0x80 | length)
        elif length < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", length)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", length)
        self._sock.settimeout(deadline)
        try:
            self._sock.sendall(bytes(head) + mask + masked)
        except socket.timeout as exc:
            raise HomeAssistantError("timeout", "WebSocket send timed out") from exc
        except OSError as exc:
            raise HomeAssistantError("transport", f"WebSocket send failed: {exc}") from exc

    def _send(self, envelope: dict, deadline: float) -> None:
        self._send_frame(1, json.dumps(envelope).encode("utf-8"), deadline)

    # -- API -------------------------------------------------------------

    def send(self, envelope: dict, timeout: float | None = None) -> int:
        """Send one JSON command; returns the command id."""
        if self._sock is None:
            raise HomeAssistantError("transport", "WebSocket is not connected")
        cmd_id = self._next_id
        self._next_id += 1
        envelope = {"id": cmd_id, **envelope}
        self._send(envelope, timeout if timeout is not None else self._config.timeout)
        return cmd_id

    def receive(self, timeout: float | None = None) -> dict:
        """Receive one JSON message. Ping is answered with pong and
        skipped; close raises HomeAssistantError. The timeout is an
        overall deadline: a hub streaming pings or junk faster than
        the timeout cannot hold the caller past it."""
        if self._sock is None:
            raise HomeAssistantError("transport", "WebSocket is not connected")
        budget = timeout if timeout is not None else self._config.timeout
        end = time.monotonic() + budget
        pings = 0
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise HomeAssistantError("timeout", "WebSocket read timed out")
            opcode, payload = self._read_frame(remaining)
            if opcode == 9:  # ping -> pong, then keep reading
                pings += 1
                if pings > 100:
                    raise HomeAssistantError(
                        "transport",
                        "WebSocket ping flood from the hub refused")
                self._send_frame(10, payload, remaining)
                continue
            if opcode == 8:  # close
                raise HomeAssistantError("transport", "WebSocket closed by the hub")
            if opcode != 1:  # text only
                raise HomeAssistantError("transport", f"unexpected WebSocket opcode {opcode}")
            value = _parse_json(payload, "WebSocket message")
            if not isinstance(value, dict):
                raise HomeAssistantError("server", "WebSocket message was not an object")
            return value

    def command(self, command_type: str, timeout: float | None = None,
                **fields):
        """Send one command and return its result. Messages that
        are not this command's result (events, other ids) are
        skipped. A failed result raises HomeAssistantError with
        the hub's error code and message named."""
        deadline = timeout if timeout is not None else self._config.timeout
        cmd_id = self.send({"type": command_type, **fields}, deadline)
        end = time.monotonic() + deadline
        skipped = 0
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise HomeAssistantError(
                    "timeout", f"{command_type}: no result before the deadline")
            msg = self.receive(remaining)
            if msg.get("type") == "auth_invalid":
                raise HomeAssistantError(
                    "auth",
                    "hub rejected the token mid-session: %s"
                    % str(msg.get("message") or ""))
            msg_id = msg.get("id")
            if (not isinstance(msg_id, int) or isinstance(msg_id, bool)
                    or msg_id != cmd_id or msg.get("type") != "result"):
                skipped += 1
                if skipped > 1000:
                    raise HomeAssistantError(
                        "server",
                        f"{command_type}: hub sent over 1000 messages "
                        "that were not this command's result")
                continue
            if msg.get("success") is True:
                return msg.get("result")
            if msg.get("success") is not False:
                raise HomeAssistantError(
                    "server",
                    f"{command_type}: hub result carried no clear "
                    "success flag; treating it as failure")
            error = msg.get("error") or {}
            if not isinstance(error, dict):
                error = {}
            code = str(error.get("code") or "")
            detail = str(error.get("message") or "the hub refused "
                         "the command")
            kind = "auth" if code in ("unauthorized",
                                      "invalid_auth") else "server"
            raise HomeAssistantError(
                kind, f"{command_type}: {detail} ({code})"
                if code else f"{command_type}: {detail}")

    def subscribe_events(self, event_type: str | None = None,
                         timeout: float | None = None) -> int:
        """Subscribe to hub events; returns the command id. The
        caller drives receive() for the events."""
        envelope: dict = {"type": "subscribe_events"}
        if event_type is not None:
            envelope["event_type"] = event_type
        return self.send(envelope, timeout)

    def close(self) -> None:
        """Close the session. Never raises."""
        sock = self._sock
        if sock is None:
            return
        try:
            self._send_frame(8, b"", 1.0)
        except Exception:  # noqa: BLE001 - close is best-effort
            pass
        self._sock = None
        self._buf = b""
        try:
            sock.close()
        except Exception:  # noqa: BLE001 - close is best-effort
            pass


def home_assistant_status(config: HomeAssistantConfig | None = None) -> dict:
    """Honest configuration status. No network call is ever made.

    Unconfigured (the only state this batch can produce, until a
    settings surface exists): {"configured": False, "reason": "no
    Home Assistant instance configured", ...} — D10 honest-empty:
    nothing connected yet. A supplied config is validated (LAN +
    token present) without connecting; a valid config reports
    configured True with the host, never the token.
    """
    if config is None:
        return {
            "configured": False,
            "reason": "no Home Assistant instance configured",
            "detail": "D10 honest-empty: nothing connected yet. "
                      "To enable: run a Home Assistant instance on your LAN "
                      "and configure its URL + long-lived access token.",
            "host": None,
            "scheme": None,
            "warning": "",
        }
    return {
        "configured": True,
        "reason": "instance configured (not connected — the client connects on explicit use only)",
        "detail": "Dormant until used: no background connection, no auto-discovery.",
        "host": config.host,
        "scheme": config.scheme,
        "warning": config.warning,
    }


def join_snapshot(areas, devices, states, entities=None):
    """Join one Home Assistant snapshot into rooms - pure, no
    network, never raises on odd shapes.

    Linkage comes from the registries: an entity registry row
    links entity_id to device_id and may carry its own area_id,
    which wins over the device's area_id (Home Assistant's own
    rule). Without entity rows, a device's `entities` list or a
    state's `device_id` links them, as before. A missing join is
    never papered over:
    - a device with no linked state shows "Unknown";
    - a state with no device but an area sits in that room's
      `states`; with neither, it is returned under
      `unassigned_states` with its entity id as-is;
    - a device with no area lands under `unassigned_devices`
      ("No room assigned"), never under a guessed room. A device
      whose entities sit in different rooms appears in each, with
      only that room's states.
    Areas with no devices are still listed. Device names use
    `name_by_user`, then `name`, then the device id; state names
    use `attributes.friendly_name`, else the entity id.
    `last_seen` is the hub's `last_updated` / `last_changed` as
    reported, never computed.

    Returns {"rooms": [{"area_id", "name", "devices": [...],
    "states": [...]}], "unassigned_devices": [...],
    "unassigned_states": [...]}. A device view is {"id", "name",
    "area_id", "states", "state_text"}; `state_text` is the one
    linked state value, "Unknown" when there is none, or "Mixed"
    when linked states disagree.
    """
    areas = [a for a in (areas or []) if isinstance(a, dict)]
    devices = [d for d in (devices or []) if isinstance(d, dict)]
    states = [s for s in (states or []) if isinstance(s, dict)]
    entities = [e for e in (entities or []) if isinstance(e, dict)]
    seen_area_ids = set()
    unique_areas = []
    for area in areas:
        area_id = str(area.get("area_id") or "")
        if area_id and area_id in seen_area_ids:
            continue
        seen_area_ids.add(area_id)
        unique_areas.append(area)
    areas = unique_areas
    seen_device_ids = set()
    unique_devices = []
    for device in devices:
        dev_id = str(device.get("id") or "")
        if dev_id and dev_id in seen_device_ids:
            continue
        seen_device_ids.add(dev_id)
        unique_devices.append(device)
    devices = unique_devices

    def _state_view(state):
        attrs = state.get("attributes") or {}
        if not isinstance(attrs, dict):
            attrs = {}
        entity_id = state.get("entity_id")
        entity_id = entity_id if isinstance(entity_id, str) else ""
        name = _clean_text(attrs.get("friendly_name")) or entity_id
        return {
            "entity_id": entity_id,
            "name": name,
            "state": _state_text(state.get("state")),
            "last_seen": _clean_text(
                state.get("last_updated")
                or state.get("last_changed"), 64),
        }

    hidden_entities = {
        str(e.get("entity_id") or "") for e in entities
        if e.get("disabled_by") or e.get("hidden_by")}
    state_by_entity = {}
    for state in states:
        view = _state_view(state)
        if (view["entity_id"]
                and view["entity_id"] not in hidden_entities
                and view["entity_id"] not in state_by_entity):
            state_by_entity[view["entity_id"]] = view
    entity_device = {}
    entity_area = {}
    seen_entity_rows = set()
    for entity in entities:
        entity_id = str(entity.get("entity_id") or "")
        if not entity_id or entity_id in seen_entity_rows:
            continue
        seen_entity_rows.add(entity_id)
        if entity.get("disabled_by") or entity.get("hidden_by"):
            continue
        if entity.get("device_id"):
            entity_device[entity_id] = str(entity["device_id"])
        if entity.get("area_id"):
            entity_area[entity_id] = str(entity["area_id"])
    for state in states:
        dev = state.get("device_id")
        if dev and state.get("entity_id"):
            entity_device.setdefault(str(state["entity_id"]), str(dev))
    for device in devices:
        dev_id = str(device.get("id") or "")
        if not dev_id:
            continue
        ents = device.get("entities")
        if isinstance(ents, list):
            for ent in ents:
                if isinstance(ent, str) and ent:
                    entity_device.setdefault(ent, dev_id)
    device_by_id = {str(d.get("id") or ""): d for d in devices
                    if d.get("id")}

    def _effective_area(entity_id):
        if entity_id in entity_area:
            return entity_area[entity_id]
        owner = entity_device.get(entity_id)
        device = device_by_id.get(owner or "")
        if device is not None:
            return str(device.get("area_id") or "")
        return ""

    entities_by_device = {}
    for entity_id, owner in entity_device.items():
        entities_by_device.setdefault(owner, []).append(entity_id)

    def _device_view(device, area_id):
        dev_id = str(device.get("id") or "")
        linked = []
        for entity_id in entities_by_device.get(dev_id, []):
            if entity_id not in state_by_entity:
                continue
            if _effective_area(entity_id) != area_id:
                continue
            linked.append(state_by_entity[entity_id])
        linked.sort(key=lambda v: v["entity_id"])
        if not linked:
            state_text = "Unknown"
        else:
            values = {v["state"] for v in linked}
            state_text = values.pop() if len(values) == 1 else "Mixed"
        return {
            "id": dev_id,
            "name": (_clean_text(device.get("name_by_user"))
                     or _clean_text(device.get("name"))
                     or dev_id or "Unnamed device"),
            "area_id": area_id,
            "states": linked,
            "state_text": state_text,
        }

    def _device_areas(device):
        dev_id = str(device.get("id") or "")
        found = {_effective_area(e)
                 for e in entities_by_device.get(dev_id, [])}
        if not found:
            found = {str(device.get("area_id") or "")}
        return found

    device_areas = {}
    devices_by_area = {}
    for device in devices:
        found = _device_areas(device)
        device_areas[id(device)] = found
        for area_id in found:
            devices_by_area.setdefault(area_id, []).append(device)
    room_states_by_area = {}
    placed = set()
    known_area_ids = {str(a.get("area_id") or "") for a in areas}
    for entity_id in sorted(state_by_entity):
        if entity_device.get(entity_id) in device_by_id:
            continue
        area_id = _effective_area(entity_id)
        if area_id and area_id in known_area_ids:
            room_states_by_area.setdefault(area_id, []).append(
                state_by_entity[entity_id])
            placed.add(entity_id)
    rooms = []
    for area in areas:
        area_id = str(area.get("area_id") or "")
        members = [_device_view(d, area_id)
                   for d in devices_by_area.get(area_id, [])] \
            if area_id else []
        room_states = room_states_by_area.get(area_id, []) \
            if area_id else []
        rooms.append({
            "area_id": area_id,
            "name": _clean_text(area.get("name")) or area_id
                    or "Unnamed room",
            "devices": members,
            "states": room_states,
        })
    unassigned_devices = [
        _device_view(d, "") for d in devices
        if "" in device_areas[id(d)]]
    linked_entities = {e for e, owner in entity_device.items()
                       if owner in device_by_id}
    unassigned_states = [
        state_by_entity[e] for e in sorted(state_by_entity)
        if e not in linked_entities and e not in placed]
    return {"rooms": rooms,
            "unassigned_devices": unassigned_devices,
            "unassigned_states": unassigned_states}


# ----------------------------------------------------------------------
# Phase 16 (16a) — smart home by voice: wake the dormant client
# through the HM-1 gate. Three funnel tools, and only three.
#
# Dormancy survives waking (D10): no module-level client, no
# auto-discovery, no network call on import or boot. A client
# exists only when build_ha_client() finds a stored host + token
# (Settings, by hand), and every control passes the HM-1 gate
# inside call_service first. The allowlist stays empty by
# default — with nothing ticked, every control refuses and says
# so. Voice grant of the home_devices permission stays refused
# (Settings → Permissions, never by voice); home_control is
# additionally bound to that permission in the funnel map, so a
# stored denial refuses before any hub call.
#
# R-16-1 (plan default, owner unanswered): lights/switches only.
# climate.set_temperature is NOT added to the gate, so "set the
# AC to 24" refuses honestly and the proof records it. Locks,
# garage doors, cameras, and any physical-security actuator are
# out of scope (§0d) and refuse here, before the gate, with the
# reason named — the gate alone would not stop a turn_on on a
# lock entity.
# ----------------------------------------------------------------------

# Domains a voice control may never actuate, whatever the
# allowlist says. Covers are included: open/close semantics
# belong to the Tier 2 hardware rule, not to this phase.
_OUT_OF_SCOPE_DOMAINS = frozenset({
    "lock", "cover", "camera", "garage_door", "alarm_control_panel",
    "siren", "valve",
})

# Spoken device-family words -> hub domain. "lights" is the
# common case; "ac" / "air conditioner" / "thermostat" resolve
# to climate so the refusal names the right thing.
_DOMAIN_WORDS = (
    (("light", "lights", "lamp", "lamps", "bulb", "bulbs"), "light"),
    (("switch", "switches", "plug", "plugs", "outlet",
      "outlets"), "switch"),
    (("fan", "fans"), "fan"),
    (("ac", "a/c", "air conditioner", "aircon", "thermostat",
      "heater", "heating", "climate"), "climate"),
    (("lock", "locks", "door lock"), "lock"),
    (("garage", "garage door"), "garage_door"),
    (("camera", "cameras"), "camera"),
    (("blind", "blinds", "curtain", "curtains", "shade",
      "shades"), "cover"),
)


def _get_ha_client():
    """(client, reason): the configured hub client, or (None,
    reason) when nothing is configured. Lazy import: the config
    module is the Settings surface, not a client dependency.
    Tests patch this seam; production never calls it without a
    voice turn behind it, so no network happens on boot."""
    from . import home_assistant_config as _hac

    return _hac.build_ha_client()


def _normalise_words(text: str) -> str:
    return " ".join(str(text or "").strip().lower().split())


def _entity_name(state: dict) -> str:
    attrs = state.get("attributes") or {}
    if not isinstance(attrs, dict):
        attrs = {}
    entity_id = state.get("entity_id")
    return _clean_text(attrs.get("friendly_name")) or (
        entity_id if isinstance(entity_id, str) else "")


def _domain_of(entity_id: str) -> str:
    return str(entity_id or "").split(".", 1)[0]


def _phrase_in_tokens(phrase: str, tokens: list) -> bool:
    parts = _normalise_words(phrase).split()
    if not parts or len(parts) > len(tokens):
        return False
    return any(tokens[i:i + len(parts)] == parts
               for i in range(len(tokens) - len(parts) + 1))


def resolve_home_entities(client, words: str,
                          *, domain: str | None = None) -> dict:
    """Resolve spoken room + device words to hub entities.

    Returns {"entities": [...], "room": str|None, "domain":
    str|None, "seen": [...]}. Room is matched against the
    allowlist's room mapping first (the rooms the user ticked);
    the remaining words match friendly_name / entity suffix,
    case-insensitive substring; ``domain`` (from _DOMAIN_WORDS
    or the caller) narrows it. ``seen`` is everything the hub
    returned in the room, so a miss can list what exists instead
    of guessing. Never raises — a hub failure returns empty
    entities with the reason in ``error``."""
    spoken = _normalise_words(words)
    spoken_tokens = spoken.split()
    raw_allowlist = getattr(client.scope, "allowlist", {})
    allowlist = dict(raw_allowlist) if isinstance(
        raw_allowlist, dict) else {}
    room = None
    room_names = sorted(
        {str(r) for r in allowlist.values() if _normalise_words(r)},
        key=lambda r: (-len(_normalise_words(r).split()),
                       -len(_normalise_words(r)), r))
    for room_name in room_names:
        if _phrase_in_tokens(room_name, spoken_tokens):
            room = room_name
            break
    wanted_domain = domain
    if wanted_domain is None:
        phrases = sorted(
            ((phrase, dom) for word_list, dom in _DOMAIN_WORDS
             for phrase in word_list),
            key=lambda item: -len(item[0].split()))
        for phrase, dom in phrases:
            if _phrase_in_tokens(phrase, spoken_tokens):
                wanted_domain = dom
                break
    try:
        states = client.get_states()
    except HomeAssistantError as err:
        return {"entities": [], "room": room, "domain": wanted_domain,
                "seen": [], "stale": [], "all": False,
                "error": _ha_error_line(err), "broad": False}
    except Exception as exc:  # noqa: BLE001 — hub failure: empty
        return {"entities": [], "room": room, "domain": wanted_domain,
                "seen": [], "stale": [], "all": False,
                "error": "could not read the hub (%s)" % plain_error_text(exc),
                "broad": False}
    # Deny-by-default: only allowlisted entities ever resolve. A
    # device the hub sees but the user never ticked is invisible
    # to voice — the miss message says so (plan §1c D3), and the
    # gate would refuse it anyway if it ever got this far.
    allowed = []
    seen_entity_ids = set()
    for state in states:
        entity_id = str(state.get("entity_id") or "")
        if entity_id not in allowlist or entity_id in seen_entity_ids:
            continue
        seen_entity_ids.add(entity_id)
        allowed.append(state)
    in_room = [s for s in allowed
               if room is None or _normalise_words(
                   allowlist.get(str(s.get("entity_id") or "")))
               == _normalise_words(room)]
    seen = in_room
    # Token-based word removal: substring removal corrupts
    # ("lights" minus "light" is "s"). Room and domain words are
    # dropped as whole tokens; what is left is the device name.
    tokens = spoken.split()
    wants_all = any(t in ("all", "every", "everywhere")
                    for t in tokens)
    if room is not None:
        room_tokens = set(_normalise_words(room).split())
        tokens = [t for t in tokens if t not in room_tokens]
    if wanted_domain is not None:
        domain_tokens = set()
        for word_list, dom in _DOMAIN_WORDS:
            if dom == wanted_domain:
                for phrase in word_list:
                    domain_tokens.update(phrase.split())
        tokens = [t for t in tokens if t not in domain_tokens]
    tokens = [t for t in tokens
              if t not in ("the", "a", "an", "all", "every",
                           "everywhere", "please")]
    device_words = " ".join(tokens)
    matches = []
    for state in in_room:
        entity_id = str(state.get("entity_id") or "")
        if wanted_domain is not None and (
                _domain_of(entity_id) != wanted_domain):
            continue
        attrs = state.get("attributes") or {}
        if not isinstance(attrs, dict):
            attrs = {}
        name = _clean_text(attrs.get("friendly_name"), 1000).lower()
        name_tokens = set(
            "".join(ch if ch.isalnum() else " "
                    for ch in name).split())
        suffix_tokens = set(entity_id.split(".", 1)[-1].split("_"))
        if not device_words:
            matches.append(state)
            continue
        wanted = set(device_words.split())
        if wanted <= name_tokens or wanted <= suffix_tokens:
            matches.append(state)
    if not matches and wanted_domain is not None and device_words:
        full = set(device_words.split())
        if room is not None:
            full.update(_normalise_words(room).split())
        for word_list, dom in _DOMAIN_WORDS:
            if dom == wanted_domain:
                for phrase in word_list:
                    if _phrase_in_tokens(phrase, spoken_tokens):
                        full.update(phrase.split())
        for state in in_room:
            entity_id = str(state.get("entity_id") or "")
            attrs = state.get("attributes") or {}
            if not isinstance(attrs, dict):
                attrs = {}
            name = _clean_text(attrs.get("friendly_name"), 1000).lower()
            name_tokens = set(
                "".join(ch if ch.isalnum() else " "
                        for ch in name).split())
            suffix_tokens = set(entity_id.split(".", 1)[-1].split("_"))
            if full == name_tokens or full == suffix_tokens:
                matches.append(state)
    stale = sorted(
        entity_id for entity_id, room_name in allowlist.items()
        if entity_id not in seen_entity_ids
        and (room is None or _normalise_words(room_name)
             == _normalise_words(room)))
    return {"entities": matches, "room": room,
            "domain": wanted_domain, "seen": seen,
            "stale": stale, "all": wants_all,
            "broad": wants_all or not device_words}


def _ha_error_line(err: HomeAssistantError) -> str:
    """One honest sentence per failure layer (§1c D6): the hub,
    the token, the gate, and the network are never blamed for
    each other."""
    if err.kind == "auth":
        return ("the hub refused my token — check it in Settings")
    if err.kind in ("timeout", "transport"):
        return ("I can't reach your Home Assistant — is it running?")
    if err.kind == "refused":
        return _clean_text(err.detail, 240) or "the home gate refused the call"
    if err.kind == "not_found":
        return ("the hub has no such device — it may have been "
                "renamed or removed in Home Assistant")
    if err.kind == "config":
        return _clean_text(err.detail, 240) or "the Home Assistant setup is wrong"
    return _clean_text(err.detail, 240) or "the hub answered with an error"


def home_list(client=None) -> str:
    """List the rooms and devices the hub can see (Phase 16 §1e
    step 1). Names the allowlisted ones and says the rest are
    visible but not controllable until allowlisted. Controls
    nothing. Never raises."""
    if client is None:
        client, reason = _get_ha_client()
        if client is None:
            return ("I can't see any smart devices — %s. Set the "
                    "hub host and token in Settings first."
                    % (reason or "no Home Assistant configured"))
    try:
        registry = client.get_registry()
        states = client.get_states()
    except HomeAssistantError as err:
        return "I can't list your smart devices — %s." % (
            _ha_error_line(err))
    except Exception as exc:  # noqa: BLE001 — hub failure: honest
        return ("I can't list your smart devices — I couldn't "
                "reach the hub (%s)." % plain_error_text(exc))
    joined = join_snapshot(registry.get("areas"),
                           registry.get("devices"), states,
                           registry.get("entities"))
    raw_allowlist = getattr(client.scope, "allowlist", {})
    allowlist = dict(raw_allowlist) if isinstance(
        raw_allowlist, dict) else {}
    allowed = set(allowlist)
    entries = []
    total = 0
    rooms_with_members = set()
    counted_devices = set()

    def _mark(state):
        return ("can control" if state["entity_id"] in allowed
                else "visible, not allowlisted")

    def _add_device(device, room_label):
        nonlocal total
        device_key = str(device.get("id") or id(device))
        first_sighting = device_key not in counted_devices
        if first_sighting:
            counted_devices.add(device_key)
            total += 1
        if device["states"]:
            for state in device["states"]:
                entries.append("%s: %s (%s, %s)" % (
                    room_label, state["name"], state["state"],
                    _mark(state)))
                rooms_with_members.add(room_label)
        elif first_sighting:
            entries.append(
                "%s: %s (unknown, the hub reports no state for it)"
                % (room_label, device["name"]))
            rooms_with_members.add(room_label)

    for room in joined["rooms"]:
        for device in room["devices"]:
            _add_device(device, room["name"])
        for state in room.get("states") or []:
            total += 1
            entries.append("%s: %s (%s, %s)" % (
                room["name"], state["name"], state["state"],
                _mark(state)))
            rooms_with_members.add(room["name"])
    for device in joined["unassigned_devices"]:
        _add_device(device, "No room")
    for state in joined["unassigned_states"]:
        total += 1
        entries.append("No room: %s (%s, %s)" % (
            state["name"], state["state"], _mark(state)))
    if not entries:
        return ("Your Home Assistant is reachable, but I can't see "
                "any devices in it yet.")
    shown = entries[:50]
    listing = "; ".join(shown)
    if len(entries) > len(shown):
        listing += "; and %d more not listed" % (
            len(entries) - len(shown))
    room_count = len(rooms_with_members - {"No room"})
    return ("I can see %d device%s in %d room%s. %s."
            % (total, "" if total == 1 else "s",
               room_count, "" if room_count == 1 else "s",
               listing))


def _home_miss_line(resolved, device) -> str:
    seen = resolved["seen"]
    if seen:
        names = ", ".join(sorted(
            {_entity_name(s) for s in seen})[:5])
        return ("I don't see a device called '%s'%s — in that "
                "room I can see: %s."
                % (device,
                   (" in the %s" % resolved["room"])
                   if resolved["room"] else "", names))
    stale = resolved.get("stale") or []
    if stale:
        return ("The allowlisted device%s %s %s not reported by "
                "the hub — %s may have been renamed or removed "
                "in Home Assistant; re-check the allowlist in "
                "Settings."
                % ("s" if len(stale) > 1 else "",
                   ", ".join(stale[:5]),
                   "are" if len(stale) > 1 else "is",
                   "they" if len(stale) > 1 else "it"))
    return ("I don't see a device called '%s' in the rooms "
            "you've allowed." % device)


_BINARY_DOMAINS = frozenset({
    "light", "switch", "fan", "input_boolean", "automation",
    "humidifier",
})
_MAX_CONTROL_ENTITIES = 50
_EXCLUSION_WORDS = ("except", "excluding", "without")


def _exclusion_refusal(device) -> str | None:
    tokens = _normalise_words(device).split()
    if (any(t in _EXCLUSION_WORDS for t in tokens)
            or "but not" in " ".join(tokens)):
        return ("I can't do exclusions like 'all lights except "
                "the kitchen' in one command - name the room or "
                "devices you do mean; I haven't changed anything.")
    return None


def _labels_for(entities, allowlist) -> dict:
    names = [_entity_name(s) for s in entities]
    labels = {}
    for state, name in zip(entities, names):
        entity_id = str(state.get("entity_id") or "")
        if names.count(name) > 1:
            room = str(allowlist.get(entity_id) or "")
            same_room = sum(
                1 for other, other_name in zip(entities, names)
                if other_name == name
                and str(allowlist.get(
                    str(other.get("entity_id") or "")) or "")
                == room)
            if room and same_room == 1:
                labels[entity_id] = "%s (%s)" % (name, room)
            else:
                labels[entity_id] = "%s (%s)" % (
                    name, entity_id.split(".", 1)[-1])
        else:
            labels[entity_id] = name
    return labels


def _stale_note(resolved) -> str:
    if not resolved.get("broad"):
        return ""
    stale = resolved.get("stale") or []
    if not stale:
        return ""
    return (" Note: %d allowlisted device%s (%s) %s not reported "
            "by the hub - %s may have been renamed or removed in "
            "Home Assistant, so %s not included."
            % (len(stale), "s" if len(stale) > 1 else "",
               ", ".join(stale[:5]),
               "are" if len(stale) > 1 else "is",
               "they" if len(stale) > 1 else "it",
               "they were" if len(stale) > 1 else "it was"))


def home_state(client, device: str) -> str:
    """Report the state of the named device(s) (read-only).
    Never raises."""
    if client is None:
        client, reason = _get_ha_client()
        if client is None:
            return ("I can't check that — %s. Set the hub host "
                    "and token in Settings first."
                    % (reason or "no Home Assistant configured"))
    refusal = _exclusion_refusal(device)
    if refusal:
        return refusal
    resolved = resolve_home_entities(client, device)
    if resolved.get("error"):
        return "I can't check that — %s." % resolved["error"]
    entities = resolved["entities"]
    if not entities:
        return _home_miss_line(resolved, device)
    raw_allowlist = getattr(client.scope, "allowlist", {})
    allowlist = dict(raw_allowlist) if isinstance(
        raw_allowlist, dict) else {}
    labels = _labels_for(entities, allowlist)
    lines = []
    for state in entities:
        entity_id = str(state.get("entity_id") or "")
        label = labels[entity_id]
        try:
            fresh = client.get_state(entity_id)
        except HomeAssistantError as err:
            lines.append("%s — %s"
                         % (label, _ha_error_line(err)))
            continue
        except Exception as exc:  # noqa: BLE001 — hub failure: honest
            lines.append("%s — I couldn't reach the hub (%s)"
                         % (label, plain_error_text(exc)))
            continue
        if not isinstance(fresh, dict) or str(
                fresh.get("entity_id") or "") != entity_id:
            lines.append("%s — the hub answered about a different "
                         "device, so I can't confirm its state"
                         % label)
            continue
        fresh_label = _entity_name(fresh)
        if label != _entity_name(state):
            fresh_label = label
        value = _state_text(fresh.get("state"))
        if value.lower() == "unavailable":
            lines.append(
                "%s is unavailable — the hub can't reach it "
                "right now" % fresh_label)
        elif value.lower() == "unknown":
            lines.append(
                "%s shows unknown — the hub has no current "
                "state for it" % fresh_label)
        else:
            lines.append("%s is %s" % (fresh_label, value))
    return "; ".join(lines) + "." + _stale_note(resolved)


def home_control(client, device: str, action: str,
                 temperature=None) -> str:
    """Turn a device on / off / toggle it by voice (Phase 16 §1e
    steps 2–4). Every control is verified by read-back: success
    is reported only when the hub's state reads the new value.
    Never raises."""
    from . import permission_grants as _pg

    allowed, _pid = _pg.check_home_device()
    if not allowed:
        return ("Home control is off — the home_devices "
                "permission is denied in Settings. Turn it on "
                "there first.")
    if client is None:
        client, reason = _get_ha_client()
        if client is None:
            return ("I can't control that — %s. Set the hub host "
                    "and token in Settings first."
                    % (reason or "no Home Assistant configured"))
    act = _normalise_words(action)
    service = {"on": "turn_on", "turn on": "turn_on",
               "off": "turn_off", "turn off": "turn_off",
               "toggle": "toggle"}.get(act)
    if temperature is not None:
        return ("I can't set a temperature - the home gate "
                "allows turn_on, turn_off and toggle only, so "
                "'set the AC to 24' isn't available, and I "
                "haven't changed anything. Ask for on, off or "
                "toggle without a temperature if that is what "
                "you mean.")
    if service is None:
        if act in ("set", "set_temperature", "set temperature"):
            return ("I can't set a temperature - the home gate "
                    "allows turn_on, turn_off and toggle only, so "
                    "'set the AC to 24' isn't available. Lights "
                    "and switches work; climate control needs the "
                    "owner's decision first.")
        return ("I don't know the action '%s' - I can turn things "
                "on, off, or toggle them."
                % _clean_text(str(action), 60))
    refusal = _exclusion_refusal(device)
    if refusal:
        return refusal
    resolved = resolve_home_entities(client, device)
    if resolved.get("error"):
        return "I can't control that - %s." % resolved["error"]
    entities = resolved["entities"]
    if not entities:
        return _home_miss_line(resolved, device)
    blocked = [s for s in entities
               if _domain_of(str(s.get("entity_id") or ""))
               in _OUT_OF_SCOPE_DOMAINS]
    if blocked:
        names = ", ".join(sorted(
            {_entity_name(s) for s in blocked}))
        return ("I can't control %s - locks, doors, cameras and "
                "other physical-security devices are out of scope "
                "for voice control; they need a physical stop "
                "independent of software. I haven't changed "
                "anything." % names)
    if len(entities) > _MAX_CONTROL_ENTITIES:
        return ("That matches %d devices - too many to switch "
                "safely in one command. Name a room to narrow "
                "it; I haven't changed anything." % len(entities))
    raw_allowlist = getattr(client.scope, "allowlist", {})
    allowlist = dict(raw_allowlist) if isinstance(
        raw_allowlist, dict) else {}
    room_by_norm = {}
    for state in entities:
        room = str(allowlist.get(
            str(state.get("entity_id") or "")) or "")
        if room:
            room_by_norm.setdefault(_normalise_words(room), room)
    match_rooms = sorted(room_by_norm.values())
    if (resolved["room"] is None and not resolved.get("all")
            and len(match_rooms) > 1):
        return ("That matches devices in more than one room "
                "(%s) - name the room, or say 'all' if you mean "
                "every one of them; I haven't changed anything."
                % ", ".join(match_rooms))
    labels = _labels_for(entities, allowlist)
    results = []
    confirmed = 0
    for state in entities:
        entity_id = str(state.get("entity_id") or "")
        domain = _domain_of(entity_id)
        label = labels[entity_id]
        before = _state_text(state.get("state")).lower()
        if domain in ("scene", "script") and service == "turn_off":
            results.append(
                "%s - a %s can't be turned off; it runs once "
                "when activated" % (label, domain))
            continue
        try:
            client.call_service(domain, service, entity_id)
        except HomeAssistantError as err:
            results.append("%s - %s"
                           % (label, _ha_error_line(err)))
            continue
        except Exception as exc:
            results.append("%s - I couldn't reach the hub (%s)"
                           % (label, plain_error_text(exc)))
            continue
        try:
            fresh = client.get_state(entity_id)
        except HomeAssistantError as err:
            results.append("%s - I asked, but I couldn't read "
                           "the state back (%s)"
                           % (label, _ha_error_line(err)))
            continue
        except Exception as exc:
            results.append("%s - I asked, but I couldn't read "
                           "the state back (%s)"
                           % (label, plain_error_text(exc)))
            continue
        if not isinstance(fresh, dict) or str(
                fresh.get("entity_id") or "") != entity_id:
            results.append("%s - I asked, but the hub answered "
                           "about a different device, so I can't "
                           "confirm the change" % label)
            continue
        new_state = _state_text(fresh.get("state"))
        lowered = new_state.lower()
        fresh_name = _entity_name(fresh)
        if label != _entity_name(state):
            fresh_name = label
        check = ("check the bulb or the hub" if domain == "light"
                 else "check the device or the hub")
        if lowered in ("unavailable", "unknown"):
            results.append(
                "%s - I asked, but it shows %s, so I can't "
                "confirm %s" % (fresh_name, new_state,
                                "it toggled" if service == "toggle"
                                else "the change"))
        elif domain in ("scene", "script") and service != "turn_off":
            confirmed += 1
            results.append("%s %s" % (
                fresh_name,
                "activated" if domain == "scene" else "ran"))
        elif service == "toggle":
            if lowered == before:
                results.append(
                    "%s - I asked, but it still shows %s, so I "
                    "can't confirm it toggled; %s"
                    % (fresh_name, new_state, check))
            else:
                confirmed += 1
                results.append("%s is now %s"
                               % (fresh_name, new_state))
        elif domain in _BINARY_DOMAINS:
            expected = "on" if service == "turn_on" else "off"
            if lowered != expected:
                results.append(
                    "%s - I asked, but it still shows %s; %s"
                    % (fresh_name, new_state, check))
            else:
                confirmed += 1
                results.append("%s is %s"
                               % (fresh_name, new_state))
        elif service == "turn_on":
            if lowered == "off":
                results.append(
                    "%s - I asked, but it still shows off; %s"
                    % (fresh_name, check))
            else:
                confirmed += 1
                results.append("%s is %s"
                               % (fresh_name, new_state))
        elif lowered == "off" or lowered != before:
            confirmed += 1
            results.append("%s is %s" % (fresh_name, new_state))
        else:
            results.append(
                "%s - I asked, but it still shows %s; %s"
                % (fresh_name, new_state, check))
    summary = ""
    if len(entities) > 1:
        summary = "%d of %d confirmed: " % (
            confirmed, len(entities))
    return summary + "; ".join(results) + "." + _stale_note(resolved)

# --- Funnel handlers (16a) -------------------------------------------

def _tool_home_list() -> str:
    """Funnel handler for home_list (Phase 16, 16a): "What smart
    devices can you see?" — read-only, controls nothing."""
    return home_list()


def _tool_home_state(device: str = "") -> str:
    """Funnel handler for home_state (Phase 16, 16a): "Is the
    bedroom light on?" — read-only."""
    if not isinstance(device, str) or not device.strip():
        return ("Tell me which device — 'is the bedroom light on?' "
                "names a room and a device.")
    return home_state(None, device)


def _tool_home_control(device: str = "", action: str = "",
                       temperature=None) -> str:
    """Funnel handler for home_control (Phase 16, 16a): "Turn off
    the bedroom lights" — gated, verified by read-back."""
    if not isinstance(device, str) or not device.strip():
        return ("Tell me which device to control — 'turn off the "
                "bedroom lights' names a room and a device.")
    if not isinstance(action, str) or not action.strip():
        return ("Tell me what to do with it — on, off, or toggle.")
    return home_control(None, device, action, temperature)


def register_all(registry) -> None:
    """Register the smart-home pack (Phase 16, 16a): home_list /
    home_state (reads) + home_control (T2, confirm-gated, HM-1
    gate + read-back verify). The module owns its catalogue via
    register_all (same pattern as the other packs). Dormancy is
    intact: with no hub configured every tool refuses with the
    setup line and no network call is made."""
    registry.register(
        name="home_list",
        description=(
            "List the smart devices your Home Assistant hub can "
            "see, by room — which ones you can control (allowlisted) "
            "and which are visible but not allowlisted yet. Read-only; "
            "it controls nothing. Use when the user asks what smart "
            "devices you can see. Needs a hub host + token in Settings; "
            "without one it says so instead of inventing devices."),
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=_tool_home_list,
    )
    registry.register(
        name="home_state",
        description=(
            "Report the state of a smart device by name — 'is the "
            "bedroom light on?' Read-only. Use when the user asks "
            "about a device's state. Needs a configured hub; without "
            "one it says so."),
        parameters={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": (
                        "The device to check, in the user's words — "
                        "room + device, e.g. 'bedroom lights'")},
            },
            "required": ["device"],
        },
        handler=_tool_home_state,
    )
    registry.register(
        name="home_control",
        description=(
            "Turn a smart device on, off, or toggle it by voice — "
            "'turn off the bedroom lights'. Gated by the HM-1 home "
            "gate (Assist-exposed + per-room allowlist) and verified "
            "by reading the state back, so success is only claimed "
            "when the hub says the state changed. Asks first. "
            "Temperature sets refuse honestly (the gate has no "
            "set_temperature action); locks, doors and cameras refuse "
            "as out of scope. Needs a hub host + token in Settings "
            "and the home_devices permission granted there."),
        parameters={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": (
                        "The device to control, in the user's words "
                        "— room + device, e.g. 'bedroom lights'")},
                "action": {
                    "type": "string",
                    "description": (
                        "One of: 'on', 'off', 'toggle'")},
                "temperature": {
                    "type": "number",
                    "description": (
                        "A temperature in degrees, for a climate "
                        "set — refused honestly: the home gate has "
                        "no temperature action")},
            },
            "required": ["device", "action"],
        },
        handler=_tool_home_control,
    )
