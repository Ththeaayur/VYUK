"""Split from core/senses.py (Phase B batch B4): family impl module. Move only — see senses.py facade."""

import http.client
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


# ---------------------------------------------------------------------------
# Proxy-aware opener (mirrors core.voice.local_assets._build_opener's policy)
# ---------------------------------------------------------------------------


def _usable_proxy(value) -> str | None:
    """A proxy value urllib can actually dial — an http/https URL
    with a host. PAC files and bare host:port junk return None."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or value.lower().endswith(".pac"):
        return None
    try:
        parts = urllib.parse.urlsplit(value)
        host = parts.hostname
        _ = parts.port  # raises on a malformed port
    except Exception:  # noqa: BLE001
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    return value


class _RefusedSchemeHandler(urllib.request.BaseHandler):
    def _refuse(self, req):
        raise urllib.error.URLError(
            "only http and https web addresses can be fetched")

    file_open = _refuse
    ftp_open = _refuse
    data_open = _refuse


class _RefusedFileHandler(_RefusedSchemeHandler,
                          urllib.request.FileHandler):
    pass


class _RefusedFTPHandler(_RefusedSchemeHandler,
                         urllib.request.FTPHandler):
    pass


class _RefusedDataHandler(_RefusedSchemeHandler,
                          urllib.request.DataHandler):
    pass


def _redirect_refusal(req, newurl):
    old_url = getattr(req, "full_url", "")
    old_scheme = urllib.parse.urlsplit(
        old_url if isinstance(old_url, str) else "").scheme.lower()
    new_scheme = urllib.parse.urlsplit(newurl or "").scheme.lower()
    if new_scheme not in ("http", "https"):
        return "only http and https web addresses can be fetched"
    if old_scheme == "https" and new_scheme == "http":
        return ("the redirect would drop the secure connection "
                "to plain http")
    raw_chain = getattr(req, "_vyuk_redirect_chain", ())
    chain = list(raw_chain) if isinstance(raw_chain, (list, tuple)) else []
    if newurl in chain:
        return "the redirect chain loops back on itself"
    if len(chain) >= 10:
        return "the redirect chain is too long"
    return None


def _stamp_redirect_chain(old_req, new_req, newurl):
    if new_req is None:
        return None
    raw_chain = getattr(old_req, "_vyuk_redirect_chain", ())
    chain = list(raw_chain) if isinstance(raw_chain, (list, tuple)) else []
    old_url = getattr(old_req, "full_url", "")
    chain.append(old_url if isinstance(old_url, str) else "")
    new_req._vyuk_redirect_chain = chain
    return new_req


class _GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, refusal_for):
        super().__init__()
        self._refusal_for = refusal_for

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        refusal = _redirect_refusal(req, newurl)
        if not refusal:
            refusal = self._refusal_for(newurl)
        if refusal:
            raise urllib.error.URLError(
                "the redirect was refused: " + refusal)
        return _stamp_redirect_chain(
            req,
            super().redirect_request(
                req, fp, code, msg, headers, newurl),
            newurl)


def _env_proxy_value(names):
    for var in names:
        if var in os.environ:
            return os.environ.get(var) or ""
    return None


def _clean_proxies() -> dict:
    found: dict = {}
    try:
        found = urllib.request.getproxies() or {}
    except Exception:
        found = {}
    merged: dict[str, str] = {}
    for scheme in ("http", "https"):
        value = found.get(scheme)
        if isinstance(value, str) and value.strip():
            merged[scheme] = value.strip()
    all_value = _env_proxy_value(("ALL_PROXY", "all_proxy"))
    if all_value is None:
        raw_all = found.get("all")
        if isinstance(raw_all, str) and raw_all.strip():
            all_value = raw_all
    if all_value is not None:
        if all_value.strip():
            for scheme in ("http", "https"):
                merged.setdefault(scheme, all_value.strip())
        else:
            merged = {}
    for scheme in ("http", "https"):
        value = _env_proxy_value(
            (f"{scheme.upper()}_PROXY", f"{scheme}_proxy"))
        if value is None:
            continue
        if value.strip():
            merged[scheme] = value.strip()
        else:
            merged.pop(scheme, None)
    return {s: u for s, v in merged.items()
            if (u := _usable_proxy(v))}


def _no_proxy_entries() -> list:
    raw = _env_proxy_value(("NO_PROXY", "no_proxy"))
    if raw is None:
        try:
            found = urllib.request.getproxies() or {}
            raw = found.get("no") or ""
        except Exception:
            raw = ""
    return [part.strip().lower()
            for part in re.split(r"[,\s]+", str(raw or ""))
            if part.strip()]


def _host_bypasses_proxy(host, port=None) -> bool:
    name = str(host or "").strip().lower().rstrip(".")
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    if not name:
        return False
    if name in ("localhost",) or name.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        address = None
    if address is not None and address.is_loopback:
        return True
    for entry in _no_proxy_entries():
        if entry == "*":
            return True
        entry_host = entry
        entry_port = None
        if entry.startswith("["):
            closing = entry.find("]")
            if closing > 0:
                entry_host = entry[1:closing]
                rest = entry[closing + 1:]
                if rest.startswith(":") and rest[1:].isdigit():
                    entry_port = int(rest[1:])
                elif rest.startswith("/"):
                    entry_host = entry_host + rest
        elif entry.count(":") == 1 and "/" not in entry:
            maybe_host, maybe_port = entry.rsplit(":", 1)
            if maybe_port.isdigit():
                entry_host, entry_port = maybe_host, int(maybe_port)
        if entry_port is not None and port is not None \
                and int(port) != entry_port:
            continue
        if "/" in entry_host and address is not None:
            try:
                if address in ipaddress.ip_network(
                        entry_host, strict=False):
                    return True
            except ValueError:
                pass
            continue
        entry_host = entry_host.rstrip(".")
        if entry_host.startswith("."):
            if name.endswith(entry_host) or name == entry_host[1:]:
                return True
        elif name == entry_host or name.endswith("." + entry_host):
            return True
    return False


def _proxy_for_scheme(scheme: str):
    try:
        return _clean_proxies().get(str(scheme or "").lower())
    except Exception:
        return None


def _proxy_for_url(url: str):
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
        scheme = parsed.scheme.lower()
        proxy = _clean_proxies().get(scheme)
        if not proxy:
            return None
        port = parsed.port or (443 if scheme == "https" else 80)
        if _host_bypasses_proxy(parsed.hostname or "", port):
            return None
        return proxy
    except Exception:
        return None


def _build_sniff_opener(extra_handlers=(), url=None):
    refused = (_RefusedFileHandler(), _RefusedFTPHandler(),
               _RefusedDataHandler())
    try:
        clean = _clean_proxies()
        if url is not None and not _proxy_for_url(url):
            clean = {}
        if clean:
            return urllib.request.build_opener(
                _BypassProxyHandler(clean), *refused,
                *extra_handlers)
    except Exception:
        pass
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), *refused, *extra_handlers)


class _BypassProxyHandler(urllib.request.ProxyHandler):
    def proxy_open(self, req, proxy, type):
        try:
            parsed = urllib.parse.urlsplit(req.full_url)
            port = parsed.port or (
                443 if parsed.scheme.lower() == "https" else 80)
            if _host_bypasses_proxy(parsed.hostname or "", port):
                return None
        except Exception:
            pass
        return super().proxy_open(req, proxy, type)


def _stamp_target(req, url: str, addresses) -> None:
    parsed = urllib.parse.urlsplit(url)
    req._vyuk_target_host = (parsed.hostname or "").lower().rstrip(".")
    req._vyuk_target_port = parsed.port or (
        443 if parsed.scheme.lower() == "https" else 80)
    req._vyuk_pinned = list(addresses or [])


def _pinned_connect(addresses, port, timeout):
    addresses = list(addresses or [])
    last_error = None
    total = float(timeout) if timeout else 10.0
    started = time.monotonic()
    for index, address in enumerate(addresses):
        remaining = total - (time.monotonic() - started)
        if remaining <= 0:
            break
        if index < len(addresses) - 1:
            budget = min(remaining, max(1.0, total / len(addresses)))
        else:
            budget = remaining
        try:
            return socket.create_connection(
                (address, port), timeout=budget)
        except OSError as exc:
            last_error = exc
    if last_error is not None:
        raise last_error
    raise OSError("no validated address to connect to")


class _PinnedHTTPConnection(http.client.HTTPConnection):
    pinned_addresses: tuple = ()
    pinned_port: int = 80

    def connect(self):
        self.sock = _pinned_connect(
            self.pinned_addresses, self.pinned_port, self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    pinned_addresses: tuple = ()
    pinned_port: int = 443

    def connect(self):
        raw = _pinned_connect(
            self.pinned_addresses, self.pinned_port, self.timeout)
        try:
            self.sock = self._context.wrap_socket(
                raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def _connection_factory(req, pinned_class, plain_class):
    pinned = tuple(getattr(req, "_vyuk_pinned", ()) or ())
    target_host = getattr(req, "_vyuk_target_host", "")
    target_port = getattr(req, "_vyuk_target_port", None)

    def factory(host, timeout=None, **kwargs):
        host_text = str(host or "").lower()
        if host_text.startswith("["):
            name = host_text[1:].split("]", 1)[0]
        else:
            name = host_text.rsplit(":", 1)[0].rstrip(".")
        if pinned and name == target_host:
            conn = pinned_class(host, timeout=timeout, **kwargs)
            conn.pinned_addresses = pinned
            conn.pinned_port = int(target_port or conn.port)
            return conn
        return plain_class(host, timeout=timeout, **kwargs)

    return factory


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(
            _connection_factory(
                req, _PinnedHTTPConnection, http.client.HTTPConnection),
            req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(
            _connection_factory(
                req, _PinnedHTTPSConnection,
                http.client.HTTPSConnection),
            req, context=self._context)


def _guarded_addresses(url: str, allow_private: bool = False):
    from .reach import url_target_refusal

    refusal, _addresses = url_target_refusal(
        url, allow_private=allow_private, resolve=False)
    if refusal:
        return refusal, []
    refusal, addresses = url_target_refusal(
        url, allow_private=allow_private)
    if refusal:
        if _proxy_for_url(url) and (
                "could not be resolved" in refusal
                or "resolved to no address" in refusal):
            return None, []
        return refusal, []
    if _proxy_for_url(url):
        return None, []
    return None, addresses


class _PinnedGuardedRedirectHandler(
        urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_private: bool = False):
        super().__init__()
        self._allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        refusal = _redirect_refusal(req, newurl)
        addresses = []
        if not refusal:
            refusal, addresses = _guarded_addresses(
                newurl, allow_private=self._allow_private)
        if refusal:
            raise urllib.error.URLError(
                "the redirect was refused: " + refusal)
        new_req = super().redirect_request(
            req, fp, code, msg, headers, newurl)
        if new_req is not None:
            _stamp_target(new_req, newurl, addresses)
            _stamp_redirect_chain(req, new_req, newurl)
        return new_req


def _build_guarded_opener(url=None, allow_private: bool = False,
                          extra_handlers=()):
    return _build_sniff_opener(
        (_PinnedGuardedRedirectHandler(allow_private),
         _PinnedHTTPHandler(), _PinnedHTTPSHandler(),
         *extra_handlers),
        url=url)


_PORTAL_MARKERS = (
    "captive portal", "sign in to wi-fi", "sign in to wifi",
    "login to wi-fi", "login to wifi", "connect to wi-fi",
    "connect to wifi", "hotspot login", "wifi login",
    "wi-fi login", "internet access is blocked",
    "please log in to access the internet",
    "please sign in to access the internet",
)


def looks_like_captive_portal(body, content_type: str = "") -> bool:
    if isinstance(body, str):
        text = body
    else:
        text = bytes(body or b"")[:65536].decode(
            "utf-8", "replace")
    low = text.lower()
    stripped = low.lstrip(" \ufeff\r\n\t")
    is_html = ("text/html" in str(content_type or "").lower()
               or stripped.startswith("<!doctype html")
               or stripped.startswith("<html"))
    if not is_html:
        return False
    if any(marker in low for marker in _PORTAL_MARKERS):
        return True
    has_password = 'type="password"' in low or "type='password'" in low
    has_login = any(word in low for word in (
        "log in", "login", "sign in", "signin"))
    return bool(has_password and has_login)


def captive_portal_line(what: str = "That") -> str:
    return (f"{what} did not come back - this network looks like "
            "it is showing a Wi-Fi sign-in page instead. Open "
            "your browser, finish the network sign-in, then "
            "try again.")


def read_capped_deadline(resp, cap: int, deadline_s: float):
    chunks = []
    total = 0
    started = time.monotonic()
    read1 = getattr(resp, "read1", None)
    while total < cap:
        if time.monotonic() - started > deadline_s:
            raise TimeoutError(
                "the answer arrived too slowly and was stopped")
        want = min(65536, cap - total)
        try:
            chunk = read1(want) if callable(read1) else resp.read(want)
        except TypeError:
            chunk = resp.read()
        if not chunk:
            break
        chunk = bytes(chunk)[:want]
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


# ---------------------------------------------------------------------------
# Wi-Fi surroundings
# ---------------------------------------------------------------------------


def _wifi_command_output(args: list[str]) -> tuple[int, str]:
    """Run a Wi-Fi listing command; (returncode, decoded stdout).
    -1 when the command could not run at all. Never raises."""
    kwargs: dict = {"capture_output": True, "timeout": 10,
                    "stdin": subprocess.DEVNULL}
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        completed = subprocess.run(args, **kwargs)
        text = (completed.stdout or b"").decode("utf-8", "replace")
        return completed.returncode, text
    except Exception:  # noqa: BLE001
        return -1, ""


def _parse_netsh_networks(text: str) -> list[dict]:
    """Parse `netsh wlan show networks mode=bssid` output.

    Pure function over canned text. Each SSID block may list
    several BSSIDs; the entry keeps the strongest signal, that
    BSSID's channel, and the AP count. Entries are deduplicated
    by SSID (netsh can repeat a block), sorted strongest-first
    and capped at 25. Hidden SSIDs (empty name) are kept as "".
    """
    found: dict[str, dict] = {}
    order: list[str] = []
    current: dict | None = None
    bssid_signal: int | None = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        m = re.match(r"SSID\s+\d+\s*:\s*(.*)$", line)
        if m:
            ssid = m.group(1).strip()
            if ssid not in found:
                found[ssid] = {"ssid": ssid, "signal": None,
                               "secured": None, "channel": None,
                               "aps": 0}
                order.append(ssid)
            current = found[ssid]
            bssid_signal = None
            continue
        if current is None:
            continue
        m = re.match(r"Authentication\s*:\s*(.+)$", line)
        if m and current["secured"] is None:
            current["secured"] = "open" not in m.group(1).lower()
            continue
        if re.match(r"BSSID\s+\d+\s*:", line):
            current["aps"] += 1
            bssid_signal = None
            continue
        m = re.match(r"Signal\s*:\s*(\d+)\s*%", line)
        if m:
            bssid_signal = int(m.group(1))
            if current["signal"] is None \
                    or bssid_signal > current["signal"]:
                current["signal"] = bssid_signal
            continue
        m = re.match(r"Channel\s*:\s*(\d+)", line)
        if m and bssid_signal is not None \
                and bssid_signal == current["signal"]:
            current["channel"] = int(m.group(1))
    nets = [found[s] for s in order]
    nets.sort(key=lambda n: (n["signal"] is not None,
                             n["signal"] or -1), reverse=True)
    return nets[:25]


def _parse_nmcli_networks(text: str) -> list[dict]:
    """Parse `nmcli -t -f SSID,SIGNAL,SECURITY,CHAN dev wifi list`.

    nmcli's terse mode separates fields with ':' and escapes a
    literal colon inside a value as '\\:'. A non-empty SECURITY
    field means the network is secured."""
    found: dict[str, dict] = {}
    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        parts = re.split(r"(?<!\\):", raw)
        if len(parts) < 2:
            continue
        ssid = parts[0].replace("\\:", ":").strip()
        try:
            signal = int(parts[1])
        except ValueError:
            signal = None
        secured = bool(len(parts) > 2 and parts[2].strip())
        channel = None
        if len(parts) > 3:
            try:
                channel = int(parts[3])
            except ValueError:
                channel = None
        prev = found.get(ssid)
        if prev is None:
            found[ssid] = {"ssid": ssid, "signal": signal,
                           "secured": secured, "channel": channel,
                           "aps": 1}
        else:
            prev["aps"] += 1
            if signal is not None and (prev["signal"] is None
                                       or signal > prev["signal"]):
                prev["signal"] = signal
                prev["channel"] = channel
    nets = list(found.values())
    nets.sort(key=lambda n: (n["signal"] is not None,
                             n["signal"] or -1), reverse=True)
    return nets[:25]


def wifi_scan() -> dict:
    """The Wi-Fi networks around this PC right now.

    {"available": bool, "networks": [{ssid, signal, secured,
    channel, aps}...], "note": str} — Windows reads netsh, Linux
    falls back to nmcli when present; anywhere else (or on any
    failure) available is False and the note says why.
    """
    try:
        if sys.platform.startswith("win"):
            rc, text = _wifi_command_output(
                ["netsh", "wlan", "show", "networks", "mode=bssid"])
            if rc == 0 and text.strip():
                nets = _parse_netsh_networks(text)
                note = (f"{len(nets)} network(s) in range."
                        if nets else
                        "netsh answered but listed no networks — "
                        "Wi-Fi may be off or out of range.")
                return {"available": True, "networks": nets,
                        "note": note}
            return {"available": False, "networks": [],
                    "note": "netsh couldn't list Wi-Fi networks "
                            "(Wi-Fi may be off, or there is no "
                            "wireless adapter)."}
        if shutil.which("nmcli"):
            rc, text = _wifi_command_output(
                ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY,CHAN",
                 "dev", "wifi", "list"])
            if rc == 0:
                nets = _parse_nmcli_networks(text)
                return {"available": True, "networks": nets,
                        "note": f"{len(nets)} network(s) in range."}
            return {"available": False, "networks": [],
                    "note": "nmcli couldn't list Wi-Fi networks."}
        return {"available": False, "networks": [],
                "note": "No Wi-Fi listing tool (netsh or nmcli) is "
                        "available on this system."}
    except Exception as e:  # noqa: BLE001
        return {"available": False, "networks": [],
                "note": f"Wi-Fi scan failed: {e}"}

