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
import math
import re
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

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
    "github.io", "gitlab.io", "bitbucket.io", "sourceforge.io",
    "readthedocs.io", "gitbook.io", "blogspot.com", "wordpress.com",
    "tumblr.com", "herokuapp.com", "netlify.app", "vercel.app",
    "pages.dev", "workers.dev", "firebaseapp.com", "web.app",
    "azurewebsites.net", "cloudfront.net", "appspot.com",
    "s3.amazonaws.com", "storage.googleapis.com", "co.com", "uk.com",
    "eu.com", "de.com", "notion.site", "framer.website",
    "webflow.io", "squarespace.com", "myshopify.com", "glitch.me",
    "repl.co", "replit.dev", "codepen.io", "surge.sh", "onrender.com",
    "railway.app", "fly.dev", "deno.dev", "supabase.co",
    "streamlit.app", "hf.space", "pythonanywhere.com",
    "000webhostapp.com", "infinityfreeapp.com", "epizy.com",
    "gov.in", "ac.in", "net.in", "org.in", "firm.in", "ind.in",
    "gen.in", "res.in", "sch.uk", "nhs.uk", "police.uk", "mod.uk",
    "amazonaws.com", "googleapis.com", "firebaseio.com",
    "cloudfunctions.net", "run.app", "azureedge.net",
    "ngrok-free.app", "ngrok.app", "ngrok.io", "trycloudflare.com",
    "loca.lt", "serveo.net", "nip.io", "sslip.io", "xip.io",
    "gov.au", "edu.au", "ac.nz", "govt.nz", "gov.br", "edu.in",
    "ac.jp", "go.jp", "ed.jp", "ne.jp", "or.jp", "co.id",
    "co.il", "co.th", "sch.ae", "blob.core.windows.net",
    "githubusercontent.com", "repl.it", "codesandbox.io",
    "stackblitz.io", "gitpod.io", "home.arpa",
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
    raw = unquote(raw)
    if any(ch in raw for ch in "/?#@\\ \t\r\n\x00"):
        return ""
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
    if len(labels) < 2 or len(labels[-1]) < 2 or labels[-1].isdigit():
        return False
    return all(
        label and len(label) <= 63
        and not label.startswith("-") and not label.endswith("-")
        and all(ch.isascii() and (ch.isalnum() or ch == "-")
                for ch in label)
        for label in labels)


def _read_file() -> dict:
    path = grants_path()
    def _no_dupes(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError("duplicate key")
            out[key] = value
        return out
    try:
        if path.is_symlink() or path.stat().st_size > 1048576:
            return {"version": _VERSION, "grants": {}}
        data = json.loads(path.read_text(encoding="utf-8"),
                          object_pairs_hook=_no_dupes)
    except FileNotFoundError:
        return {"version": _VERSION, "grants": {}}
    except (OSError, ValueError):
        # Corrupt file: fail closed to no grants rather than
        # guessing at content. The file is rewritten on the next
        # grant.
        return {"version": _VERSION, "grants": {}}
    if not isinstance(data, dict):
        return {"version": _VERSION, "grants": {}}
    if "version" in data and data.get("version") is not _VERSION:
        return {"version": _VERSION, "grants": {}}
    grants = data.get("grants") or {}
    if not isinstance(grants, dict):
        return {"version": _VERSION, "grants": {}}
    clean = {}
    for key, entry in grants.items():
        norm = _normalise_domain(key)
        if not isinstance(entry, dict):
            continue
        stamp = entry.get("granted_at")
        if stamp is not None and (
                isinstance(stamp, bool)
                or not isinstance(stamp, (int, float))
                or not math.isfinite(stamp) or stamp < 0):
            continue
        if norm and _grantable_shape(norm):
            clean[norm] = entry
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
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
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
    if isinstance(host_or_url, str):
        authority = host_or_url.strip().lower()
        if "://" in authority:
            authority = authority.split("://", 1)[1]
        authority = authority.split("/", 1)[0].split("?", 1)[0]
        authority = authority.split("#", 1)[0].rsplit("@", 1)[-1]
        if ":" in authority and not authority.startswith("["):
            port = authority.rsplit(":", 1)[1]
            if not port.isdigit() or not 1 <= int(port) <= 65535:
                raise ValueError(
                    "Not a usable site - the port in that address "
                    "is not a real port, so nothing was granted")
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
        raw = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069"
                     r"\ufeff\x00-\x1f\x7f-\x9f]", " ", raw)
        cleaned = " ".join(raw.split())[:120]
        host = cleaned if re.fullmatch(
            r"[a-z0-9][a-z0-9.-]*", cleaned.lower()) else "this site"
    return (
        f"Allow VYUK to work on {host}? That covers the site and "
        "its subdomains, and the "
        "grant stays until you take it back in Settings, Browser "
        "control. She can see the page and click what you ask her "
        "to there; a grant never covers a password field, a "
        "CAPTCHA, or sending a message.")


def grant_site(host_or_url: str) -> dict:
    with _LOCK:
        return _grant_site_impl(host_or_url)


def revoke_site(host_or_url: str) -> dict:
    with _LOCK:
        return _revoke_site_impl(host_or_url)
