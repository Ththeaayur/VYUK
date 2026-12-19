"""PC-to-PC remote control client (Phase 21 §8).

The other half of the companion protocol (core/companion.py): this
PC drives ANOTHER PC that runs VYUK's companion server (the same
server a phone browser drives). Thin, typed, stdlib-only
(urllib) — no new transport, no new auth shape. Protocol
constants are imported from companion.py, never duplicated:
the cookie name, the default port, the session TTL.

Security, same as the companion itself:
- LAN-only: every request resolves the target host and refuses
  unless the address is private or loopback — a public address
  is never contacted, and there is no cloud hop.
- PIN pairing: the target's fresh 6-digit PIN (shown only on
  the target's screen, never stored, never logged) is exchanged
  once for a session token; the token lives in memory only
  (``self._token``), dies with the client, and is revoked by
  unpair().
- Power is two-step by design: shutdown/restart need
  confirm=True in the request, and the target's funnel still
  pops its own desktop confirmation — the client cannot shut a
  PC down silently.
- Files are download-only through this client (no upload
  endpoint is called): the target's files_root grant is read,
  never written to.

Never raises: every method returns (ok, payload-or-reason), so
a dead target, a refused PIN, or a lost network is a readable
refusal, never a crash. The one honest limit carried from the
companion: the screen is ~1 frame per second (the server
throttles to 2/sec), and there is no acknowledgement that a
woken PC actually woke — wake_on_lan only sends the packet.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import urllib.error
import urllib.request
from http.cookies import SimpleCookie

from .companion import _COOKIE_NAME, _DEFAULT_PORT, _SESSION_TTL_S

__all__ = ["CompanionClient", "CompanionError"]


class CompanionError(Exception):
    """A refused or failed companion request (never raised across
    the client boundary — methods return it as a reason)."""


def _urllib_transport(method, url, body, headers):
    """The real transport: (status, headers-dict, body-bytes).
    Raises CompanionError on any network failure."""
    request = urllib.request.Request(url, data=body, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    from .senses_wifi import (_RefusedDataHandler, _RefusedFileHandler,
                              _RefusedFTPHandler)

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect(),
        _RefusedFileHandler(), _RefusedFTPHandler(),
        _RefusedDataHandler())
    try:
        with opener.open(request, timeout=15) as resp:
            from . import record_family as _rf

            _rf.record_egress_quiet(
                "companion-phone", "companion-session",
                purpose="to drive another PC on your home "
                        "network, at most one entry an hour",
                dedupe_seconds=3600)
            raw_headers = {}
            for key, value in resp.headers.items():
                raw_headers.setdefault(key, value)
            cap = (50 * 1024 * 1024
                   if "/api/files/download" in url
                   else 16 * 1024 * 1024)
            raw = resp.read(cap + 1)
            if len(raw) > cap:
                raise CompanionError(
                    "The other PC sent more data than I can read.")
            return resp.status, raw_headers, raw
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read(65536)
    except Exception as exc:  # noqa: BLE001 — any network failure
        raise CompanionError("Could not reach %s (%s)" % (url, exc))


class CompanionClient:
    """A paired session with one companion server."""

    def __init__(self, host, port=None, transport=None):
        self.host = host.strip() if isinstance(host, str) else ""
        if isinstance(port, bool) or (
                port is not None and not isinstance(port, int)):
            parsed_port = 0
        elif port is None or port == 0:
            parsed_port = _DEFAULT_PORT
        else:
            parsed_port = port
        self.port = parsed_port if 1 <= parsed_port <= 65535 else 0
        self._transport = transport or _urllib_transport
        self._token = None

    # -- state --------------------------------------------------------
    @property
    def paired(self):
        return self._token is not None

    @property
    def base_url(self):
        return "http://%s:%d" % (self.host, self.port)

    # -- internals ----------------------------------------------------
    def _check_lan(self):
        if not self.host:
            return False, "No target host given.", None
        if not self.port:
            return False, "That port is not usable.", None
        if any(ch in self.host for ch in "/@\\?# \t\r\n"):
            return False, "%r is not a plain host." % self.host, None
        try:
            infos = socket.getaddrinfo(
                self.host, self.port, proto=socket.IPPROTO_TCP)
        except Exception as exc:
            return False, ("Could not resolve %r (%s) — is it on "
                           "this network?" % (self.host, exc)), None
        if not infos:
            return False, "Could not resolve %r." % self.host, None
        networks = (
            ipaddress.ip_network("10.0.0.0/8"),
            ipaddress.ip_network("172.16.0.0/12"),
            ipaddress.ip_network("192.168.0.0/16"),
            ipaddress.ip_network("169.254.0.0/16"),
            ipaddress.ip_network("198.18.0.0/15"),
            ipaddress.ip_network("127.0.0.0/8"),
            ipaddress.ip_network("::1/128"),
        )
        pinned = None
        for info in infos:
            try:
                address = ipaddress.ip_address(info[4][0])
            except ValueError:
                return False, "%r is not an IP address." % self.host, None
            if not any(address in net for net in networks):
                return False, (
                    "%s (%s) is not a private LAN address — "
                    "PC-to-PC control is LAN-only, so I will "
                    "not contact it." % (self.host, address)), None
            if pinned is None:
                pinned = str(address)
        return True, "", pinned

    def _request(self, method, path, body=None, auth=True):
        """(True, (status, headers, body-bytes)) or (False, reason)."""
        ok, reason, pinned = self._check_lan()
        if not ok:
            return False, reason
        headers = {"Content-Type": "application/json"}
        if auth and self._token:
            headers["Cookie"] = "%s=%s" % (_COOKIE_NAME, self._token)
        payload = None
        if body is not None:
            try:
                payload = json.dumps(body).encode("utf-8")
            except (TypeError, ValueError) as exc:
                return False, "Could not encode the request (%s)." % exc
        try:
            authority = ("[%s]" % pinned if ":" in pinned else pinned)
            status, resp_headers, raw = self._transport(
                method, "http://%s:%d%s" % (authority, self.port, path),
                payload, headers)
        except CompanionError as exc:
            return False, str(exc)
        except Exception as exc:  # noqa: BLE001 — a broken transport
            return False, "Could not reach %s (%s)." % (
                self.base_url, exc)
        return True, (status, resp_headers, raw)

    @staticmethod
    def _json(raw):
        if not isinstance(raw, (bytes, bytearray)) or len(raw) > 1048576:
            return None
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None
        return parsed if isinstance(parsed, dict) else None

    def _call(self, method, path, body=None, auth=True):
        """(True, payload-dict) or (False, reason) for JSON calls."""
        ok, result = self._request(method, path, body, auth=auth)
        if not ok:
            return False, result
        status, _headers, raw = result
        payload = self._json(raw)
        if payload is None:
            return False, ("The other PC answered in a way I "
                           "couldn't read (HTTP %d)." % status)
        if status >= 400:
            return False, str(payload.get("error") or
                              "The other PC refused (HTTP %d)."
                              % status)
        return True, payload

    # -- pairing ------------------------------------------------------
    def pair(self, pin):
        """Exchange the target's fresh 6-digit PIN for a session
        token (in memory only). (True, '') or (False, reason)."""
        if not isinstance(pin, str):
            return False, ("Give the PIN as the 6 digits shown "
                           "on the other PC's companion screen.")
        pin = pin.strip()
        if not pin:
            return False, ("No PIN given — read the 6-digit PIN off "
                           "the other PC's companion screen.")
        ok, result = self._request(
            "POST", "/api/pair", {"pin": pin}, auth=False)
        if not ok:
            return False, result
        status, headers, raw = result
        payload = self._json(raw)
        if status == 429:
            return False, ("Too many wrong PINs — the other PC "
                           "locked pairing for a minute.")
        if status == 401:
            return False, ("Wrong PIN — check the 6 digits on the "
                           "other PC's screen and try again.")
        if status != 200 or (payload or {}).get("paired") is not True:
            return False, str((payload or {}).get("error") or
                              "Pairing failed (HTTP %d)." % status)
        cookie_header = ""
        for key, value in (headers or {}).items():
            if str(key).lower() == "set-cookie":
                cookie_header = value or ""
                break
        cookie = SimpleCookie(cookie_header)
        morsel = cookie.get(_COOKIE_NAME)
        if morsel is None or not morsel.value:
            return False, ("The other PC paired but sent no session "
                           "token — try again.")
        self._token = morsel.value
        return True, ""

    def unpair(self):
        """Revoke the session token on the target and forget it
        here. Always succeeds locally — even when the target is
        already gone, the token is forgotten."""
        if self._token:
            self._call("POST", "/api/unpair", {})
        self._token = None
        return True, ""

    # -- reads --------------------------------------------------------
    def status(self):
        """(True, status-dict) or (False, reason)."""
        return self._call("GET", "/api/status")

    def screen(self):
        """(True, jpeg-bytes) or (False, reason). ~1 fps by
        design — the server throttles frames to 2/sec."""
        ok, result = self._request("GET", "/screen.jpg")
        if not ok:
            return False, result
        status, headers, raw = result
        if status != 200:
            payload = self._json(raw) or {}
            return False, str(payload.get("error") or
                              "Screen unavailable (HTTP %d)." % status)
        for key, value in (headers or {}).items():
            if str(key).lower() == "content-type" and \
                    "image/" not in str(value or "").lower():
                return False, ("The other PC sent something that "
                               "is not a screen image.")
        return True, raw

    def clipboard_get(self):
        """(True, {"text", "note"}) or (False, reason). The text
        is the funnel's clipboard description (truncated, secret
        -looking values masked) — the same description VYUK gives
        in chat, not the raw clipboard."""
        return self._call("GET", "/api/clipboard")

    def list_files(self, path=""):
        """(True, {"path", "parent", "entries"}) or (False, reason)."""
        from urllib.parse import quote

        if not isinstance(path, str):
            return False, "Give the folder path as text."
        query = "?path=%s" % quote(path) if path else ""
        return self._call("GET", "/api/files" + query)

    def download_file(self, path):
        """(True, (filename, bytes)) or (False, reason).
        Download-only; the 50 MB cap is enforced by the server."""
        from urllib.parse import quote

        if not isinstance(path, str) or not path:
            return False, "Give the file path as text."
        ok, result = self._request(
            "GET", "/api/files/download?path=%s" % quote(path))
        if not ok:
            return False, result
        status, headers, raw = result
        if status != 200:
            payload = self._json(raw) or {}
            return False, str(payload.get("error") or
                              "Download failed (HTTP %d)." % status)
        content_type = ""
        for key, value in (headers or {}).items():
            if str(key).lower() == "content-type":
                content_type = str(value or "").lower()
                break
        if "application/json" in content_type:
            payload = self._json(raw) or {}
            return False, str(payload.get("error") or
                              "Download failed (HTTP %d)." % status)
        disposition = ""
        for key, value in (headers or {}).items():
            if str(key).lower() == "content-disposition":
                disposition = str(value or "")
                break
        filename = ""
        if 'filename="' in disposition:
            filename = disposition.split('filename="', 1)[1].split(
                '"', 1)[0]
        filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
        return True, (filename or path.rsplit("/", 1)[-1], raw)

    # -- actions ------------------------------------------------------
    def touch(self, action, dx=None, dy=None, fx=None, fy=None,
              amount=None):
        """click / double_click / right_click / scroll / move /
        drag. Absolute taps use fx/fy (fractions of the screen);
        touchpad moves use dx/dy. Neither means the current
        cursor position for click-family actions."""
        import math

        if not isinstance(action, str):
            return False, "Give the touch action as text."
        act = action.strip().lower()
        if act not in ("move", "click", "double_click",
                       "right_click", "scroll", "drag"):
            return False, f"Unknown touch action: {action!r}."
        body = {"action": act}
        for name, value, whole in (("dx", dx, True), ("dy", dy, True),
                                   ("fx", fx, False),
                                   ("fy", fy, False),
                                   ("amount", amount, True)):
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(
                    value, (int, float)) or not math.isfinite(value):
                return False, f"{name} must be a finite number."
            if whole and float(value) != int(value):
                return False, f"{name} must be a whole number."
            body[name] = int(value) if whole else float(value)
        if ("fx" in body) != ("fy" in body):
            return False, "fx and fy must be given together."
        if ("dx" in body or "dy" in body) and "fx" in body:
            return False, "Give either dx/dy or fx/fy, not both."
        if act == "scroll" and ("dx" in body or "dy" in body):
            return False, "Scroll takes an amount, not dx/dy."
        if body.get("amount") == 0:
            return False, "Scroll amount must not be 0."
        for name in ("dx", "dy"):
            if name in body and not -10000 <= body[name] <= 10000:
                return False, f"{name} must be from -10000 to 10000."
        if "amount" in body and not -20 <= body["amount"] <= 20:
            return False, "Scroll amount must be from -20 to 20."
        if "fx" in body and not (0.0 <= body["fx"] <= 1.0
                                 and 0.0 <= body["fy"] <= 1.0):
            return False, "fx/fy must be numbers 0..1."
        ok, payload = self._call("POST", "/api/touch", body)
        if not ok:
            return False, payload
        return True, str(payload.get("result") or "Done.")

    def type_text(self, text):
        if not isinstance(text, str):
            return False, "Give that as text."
        ok, payload = self._call(
            "POST", "/api/type", {"text": text})
        if not ok:
            return False, payload
        return True, str(payload.get("result") or "Typed.")

    def press_key(self, keys):
        if not isinstance(keys, str):
            return False, "Give that as text."
        ok, payload = self._call(
            "POST", "/api/key", {"keys": keys})
        if not ok:
            return False, payload
        return True, str(payload.get("result") or "Pressed.")

    def media(self, action=None, percent=None):
        if (action is None) == (percent is None):
            return False, "Give one media action or one volume percent."
        body = {}
        if percent is not None:
            if isinstance(percent, bool) or not isinstance(
                    percent, (int, float)):
                return False, "percent must be a whole number 0..100."
            as_float = float(percent)
            if as_float != as_float or as_float in (
                    float("inf"), float("-inf")) \
                    or as_float != int(as_float) \
                    or not 0 <= as_float <= 100:
                return False, "percent must be a whole number 0..100."
            body["percent"] = int(as_float)
        else:
            if not isinstance(action, str):
                return False, "Give the media action as text."
            action = action.strip().lower()
            if action not in ("play_pause", "next", "previous", "stop"):
                return False, f"Unknown media action: {action!r}."
            body["action"] = action
        ok, payload = self._call("POST", "/api/media", body)
        if not ok:
            return False, payload
        return True, str(payload.get("result") or "Done.")

    def clipboard_set(self, text):
        if not isinstance(text, str):
            return False, "Give that as text."
        ok, payload = self._call(
            "POST", "/api/clipboard", {"text": text})
        if not ok:
            return False, payload
        return True, str(payload.get("result") or "Clipboard set.")

    def notify(self, text):
        """Set the banner the target's companion shows (its status
        payload / phone page): the target owner can see a remote
        session is active. (True, '') or (False, reason)."""
        if not isinstance(text, str):
            return False, "Give the banner text as text."
        ok, payload = self._call(
            "POST", "/api/notify", {"text": text})
        if not ok:
            return False, payload
        return True, ""

    def power(self, action, confirm=False):
        """lock / sleep / shutdown / restart. Shutdown and restart
        need confirm=True — the first call without it is refused
        by the server, and the target's funnel still pops its own
        desktop confirmation."""
        if not isinstance(action, str):
            return False, "Give the power action as text."
        body = {"action": action.strip().lower()}
        if body["action"] in ("shutdown", "restart"):
            body["confirm"] = confirm is True
        ok, payload = self._call("POST", "/api/power", body)
        if not ok:
            return False, payload
        return True, str(payload.get("result") or "Done.")
