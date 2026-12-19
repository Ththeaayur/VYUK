"""Feed transport rules — split from updater.py (B24)."""
from __future__ import annotations

import urllib.error
import urllib.request
from .updater_paths import _LOOPBACK_HOSTS  # INTENTIONAL: shared constant


def _transport_error(url: str) -> str | None:
    """None when `url` may be fetched, else the refusal reason.
    HTTPS everywhere; plaintext HTTP only to loopback hosts."""
    if not isinstance(url, str) or not url or len(url) > 4096 or \
            any(c <= " " or c == "\x7f" for c in url):
        return "unusable update URL"
    try:
        parsed = urllib.request.urlparse(url)
        _port = parsed.port
    except Exception:  # noqa: BLE001
        return f"unparseable URL: {url!r}"
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme in ("https", "http") and not host:
        return "update URL names no host"
    if parsed.username or parsed.password:
        return "update URL must not carry credentials"
    if scheme == "https":
        return None
    if scheme == "http" and host in _LOOPBACK_HOSTS:
        return None
    if scheme == "http":
        return ("plaintext HTTP update URLs are refused — the feed "
                "and the update zip must be served over HTTPS")
    return f"unsupported update URL scheme: {scheme or '(none)'}"


class _UpdateRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        refusal = _transport_error(newurl)
        if refusal:
            raise urllib.error.URLError(
                "the update redirect was refused: " + refusal)
        chain = list(getattr(req, "_vyuk_redirect_chain", ()) or ())
        if newurl in chain or len(chain) >= 10:
            raise urllib.error.URLError(
                "the update redirect chain loops or is too long")
        new_req = super().redirect_request(
            req, fp, code, msg, headers, newurl)
        if new_req is not None:
            new_req._vyuk_redirect_chain = chain + [
                getattr(req, "full_url", "") or ""]
        return new_req


def _opener_for(url: str) -> urllib.request.OpenerDirector:
    """System-proxy opener (v3.3 behaviour), except loopback hosts,
    which are never proxied."""
    host = (urllib.request.urlparse(url).hostname or "").lower()
    if host in _LOOPBACK_HOSTS:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _UpdateRedirectHandler())
    try:
        from ..senses_wifi import (_BypassProxyHandler,
                                   _clean_proxies, _proxy_for_url)

        if _proxy_for_url(url):
            return urllib.request.build_opener(
                _BypassProxyHandler(_clean_proxies()),
                _UpdateRedirectHandler())
    except Exception:
        pass
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _UpdateRedirectHandler())


def _configured_feed_url() -> str:
    try:
        from ..config import config  # Phase 3 H1: target stays flat in core/
        return (getattr(config, "update_feed_url", "") or "").strip()
    except Exception:  # noqa: BLE001 — a config hiccup means "no feed"
        return ""
