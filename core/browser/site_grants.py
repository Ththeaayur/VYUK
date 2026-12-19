"""Per-site browser grants (commercial Phase 3, extension-first).

Own code — nothing adopted.

The extension-first permission model (revised commercial plan §5.3-§5.4):
``activeTab`` + ``optional_host_permissions`` (``https://*/*``,
``http://*/*``), requested per site at first use. There is no
standing ``<all_urls>`` grant and no hard allowlist of sites a
goal may touch. A site joins by the user's own yes, in context,
never by being visited and never by an owner-maintained list.

File: ``<app data>/browser_site_grants.json``::

    {"version": 1, "grants": {"example.com": {"granted_at": 1733...}}}

Same shape as the denylist store (``core/browser/denylist.py``):
app-data JSON, stdlib only, exact domain + subdomains. A grant
never overrides the denylist — a denylisted host stays refused
whatever grants say — and a grant never covers a password field,
a CAPTCHA, or a messaging send (those guards live in
``core/browser_scope.py`` / ``core/browser_gates.py`` and are
unchanged by this module).
"""

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

_VERSION = 1
_FILENAME = "browser_site_grants.json"
_LOCK = threading.RLock()
_MAX_GRANTS = 500
_PUBLIC_SUFFIXES = frozenset({
    "ac.uk", "co.in", "co.jp", "co.kr", "co.nz", "co.uk", "co.za",
    "com.ar", "com.au", "com.bd", "com.br", "com.cl", "com.cn",
    "com.co", "com.eg", "com.hk", "com.mx", "com.my", "com.ng",
    "com.pe", "com.ph", "com.pk", "com.pl", "com.sg", "com.tr",
    "com.tw", "com.ua", "com.ve", "com.vn", "gov.uk", "net.au",
    "org.au", "org.uk",
})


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


def grants_path() -> Path:
    """Full path of the grants file (app data)."""
    return _app_data_dir() / _FILENAME


def _normalise_domain(value: str) -> str:
    """Lower-case a domain, stripping scheme, port, path and a
    trailing dot. Returns ``""`` when nothing usable remains."""
    if not isinstance(value, str):
        return ""
    raw = value.strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        raw = urlparse(raw).netloc or raw.split("://", 1)[1]
    raw = raw.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if "@" in raw:  # userinfo@host — keep only the host
        raw = raw.rsplit("@", 1)[1]
    if raw.startswith("["):  # IPv6 literal — not a grantable domain
        return ""
    if ":" in raw:  # host:port — keep only the host
        raw = raw.split(":", 1)[0]
    raw = raw.rstrip(".").lstrip(".")
    if raw.startswith("*."):
        raw = raw[2:]
    if not raw:
        return ""
    try:
        return ".".join(
            label.encode("idna").decode("ascii")
            for label in raw.split("."))
    except (UnicodeError, ValueError):
        return ""


def host_of(value: str) -> str:
    """Host part of a URL or a bare host, lower-cased, or ``""``."""
    return _normalise_domain(value)


def _grantable_shape(host: str) -> bool:
    if not host or len(host) > 253 or host in _PUBLIC_SUFFIXES:
        return False
    if host == "localhost":
        return True
    labels = host.split(".")
    if len(labels) < 2 or labels[-1].isdigit():
        return False
    return all(
        label and len(label) <= 63
        and not label.startswith("-") and not label.endswith("-")
        and all(ch.isascii() and (ch.isalnum() or ch == "-")
                for ch in label)
        for label in labels)


def _read_file() -> dict:
    path = grants_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": _VERSION, "grants": {}}
    except (OSError, ValueError):
        # Corrupt file: fail closed to no grants rather than
        # guessing at content. The file is rewritten on the next
        # grant.
        return {"version": _VERSION, "grants": {}}
    if not isinstance(data, dict):
        return {"version": _VERSION, "grants": {}}
    grants = data.get("grants") or {}
    if not isinstance(grants, dict):
        return {"version": _VERSION, "grants": {}}
    clean = {}
    for key, entry in grants.items():
        norm = _normalise_domain(key)
        if norm and _grantable_shape(norm):
            clean[norm] = entry if isinstance(entry, dict) else {}
        if len(clean) >= _MAX_GRANTS:
            break
    return {"version": _VERSION, "grants": clean}


def _write_file(grants: dict) -> None:
    path = grants_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": _VERSION,
               "grants": {k: grants[k] for k in sorted(grants)}}
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", dir=str(path.parent))
    try:
        os.close(fd)
        with open(tmp_name, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2) + "\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _domain_matches(host: str, domain: str) -> bool:
    """Exact domain + subdomains: ``host == domain`` or ``host``
    ends with ``"." + domain``. A suffix that is not a subdomain
    boundary (``notbank.com`` vs ``bank.com``) does NOT match."""
    host = (host or "").lower().rstrip(".")
    domain = (domain or "").lower().rstrip(".")
    return bool(host and domain) and (
        host == domain or host.endswith("." + domain))


def is_granted(host_or_url: str) -> bool:
    """True when the host (or the URL's host) has a stored grant,
    exact or via a parent-domain grant."""
    host = _normalise_domain(host_or_url)
    if not host:
        return False
    try:
        from . import denylist as _deny
        if _deny.is_denied_url(host_or_url):
            return False
    except Exception:  # noqa: BLE001 — denylist unreadable: no grant
        return False
    grants = _read_file()["grants"]
    return any(_domain_matches(host, granted) for granted in grants)


def validate_grantable(host_or_url: str) -> str:
    """The grantability check without storing anything (Tier 5
    C-M14): returns the normalised host, or raises
    :class:`ValueError` on an empty/unusable host, or when the
    host is denylisted (a grant never overrides the denylist).
    :func:`grant_site` uses this; :func:`request_site_grant`
    calls it before asking the browser, so an unusable host
    fails before anything is stored."""
    host = _normalise_domain(host_or_url)
    if not host:
        raise ValueError("Not a usable site - give a site like "
                         "example.com")
    if len(host) > 253:
        raise ValueError(
            "That site name is %d characters long - a real site "
            "name is at most 253 characters, so nothing was "
            "granted" % len(host))
    if not _grantable_shape(host):
        raise ValueError(
            "Not a usable site name - give one site like "
            "example.com, with letters, numbers and hyphens "
            "between the dots. A bare ending like com, or a "
            "shared ending like co.uk, would grant every site "
            "under it, so it is never granted")
    try:
        from . import denylist as _deny
        if _deny.is_denied_url(host_or_url):
            raise ValueError(
                f"{host} is on the browser denylist — refusing the grant")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(
            "the browser denylist could not be read - nothing "
            "was granted") from exc
    return host


def _grant_site_impl(host_or_url: str) -> dict:
    """Record the user's yes for a site. Returns the updated
    grants dict. Raises :class:`ValueError` on an empty/unusable
    host, or when the host is denylisted (a grant never overrides
    the denylist)."""
    host = validate_grantable(host_or_url)
    grants = _read_file()["grants"]
    if host not in grants and len(grants) >= _MAX_GRANTS:
        raise ValueError(
            "There are already %d granted sites, the most VYUK "
            "keeps - take one back in Settings, then grant this "
            "one" % _MAX_GRANTS)
    grants[host] = {"granted_at": time.time()}
    _write_file(grants)
    return grants


def _revoke_site_impl(host_or_url: str) -> dict:
    """Remove a site's grant (and its subdomains' inherited
    cover, which came from it). Returns the updated grants dict."""
    host = _normalise_domain(host_or_url)
    grants = _read_file()["grants"]
    if not host or not _grantable_shape(host):
        return grants
    kept = {g: v for g, v in grants.items()
            if g != host and not g.endswith("." + host)}
    if len(kept) != len(grants):
        _write_file(kept)
    return kept


def list_grants() -> list:
    """The granted hosts, sorted; ``[]`` when nothing is stored yet."""
    return sorted(_read_file()["grants"])


def site_grant_prompt(host_or_url: str) -> str:
    """The plain-words per-site ask, shown in context at first
    use of a site (the extension asks the same question in the
    browser; this is VYUK's side of it). No jargon: no host,
    no permission, no origin."""
    host = _normalise_domain(host_or_url)
    if not _grantable_shape(host):
        host = ""
    if not host:
        raw = host_or_url if isinstance(host_or_url, str) else ""
        host = " ".join(raw.split())[:120] or "this site"
    return (
        f"Allow VYUK to work on {host}? She can only see the page "
        "and click what you ask her to while you're on that site — "
        "nothing else changes, and you can take it back any time "
        "in Settings → Browser control.")


def grant_site(host_or_url: str) -> dict:
    with _LOCK:
        return _grant_site_impl(host_or_url)


def revoke_site(host_or_url: str) -> dict:
    with _LOCK:
        return _revoke_site_impl(host_or_url)
