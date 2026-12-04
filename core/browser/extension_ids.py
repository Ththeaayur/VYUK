"""Extension ids for the native-messaging host (Tier 5, C-H6).

Own code — nothing adopted.

Chrome/Edge derive an extension's id from its public key
(Chromium ``GenerateId``): SHA-256 over the DER-encoded public
key (the manifest ``"key"`` field, base64), first 16 bytes,
hex-encoded, each hex digit ``0``-``f`` mapped to a letter
``a``-``p``. The id is therefore stable and derivable from the
shipped ``browser_extension/manifest.json`` — no store round
trip is needed for unpacked/dev installs, and the dev id is the
fallback whenever no store-assigned id is configured yet.

Store-assigned ids (known only after first publish, different
per store) live in the shipped config
``browser_extension/extension_ids.json``: ``{"chrome": id|None,
"edge": id|None, "firefox": gecko-id|None}``. Firefox's id is
its ``gecko.id`` (known in advance, in
``browser_extension/store/manifest.firefox.json``).

Resolution order for one browser: explicit argument > shipped
config > dev id derived from the manifest ``"key"``. A caller
that ends with no id for a browser simply has no origin for
that browser — ``register_browser_host`` must then preserve
whatever origins the manifest on disk already carries, and
refuse to write a manifest with none at all (a manifest with
``allowed_origins: []`` accepts no extension, so writing one
is worse than writing nothing).
"""

import base64
import hashlib
import json
import re
import sys
from pathlib import Path

# A Chrome/Edge extension id: exactly 32 letters a-p.
_CHROME_ID_RE = re.compile(r"^[a-p]{32}$")

# Hex digit -> Chromium id letter (0->a, ..., f->p).
_HEX_TO_ID = str.maketrans("0123456789abcdef", "abcdefghijklmnop")


def is_valid_chrome_extension_id(value) -> bool:
    """True when ``value`` is a 32-letter a-p Chrome/Edge id."""
    return isinstance(value, str) and bool(_CHROME_ID_RE.match(value))


def extension_id_from_key(key_b64) -> str | None:
    """The Chrome/Edge extension id for a manifest ``"key"`` value.

    Base64-decodes the DER public key, SHA-256-hashes it, keeps
    the first 16 bytes, hex-encodes them and maps ``0``-``f`` to
    ``a``-``p`` (Chromium ``GenerateId``). Returns None when the
    key is absent, unparseable, or not base64 (a PEM-wrapped key
    is unwrapped first). Never raises.
    """
    if not key_b64 or not isinstance(key_b64, str):
        return None
    text = key_b64.strip()
    if text.startswith("-----BEGIN"):
        # PEM wrapper: drop the header/footer lines, collapse the rest.
        lines = [ln.strip() for ln in text.splitlines()
                 if ln.strip() and not ln.strip().startswith("-----")]
        text = "".join(lines)
    try:
        raw = base64.b64decode(text, validate=True)
    except Exception:  # noqa: BLE001 — unparseable key: no id
        return None
    if not raw:
        return None
    digest = hashlib.sha256(raw).hexdigest()[:32]
    return digest.translate(_HEX_TO_ID)


def _frozen_browser_extension_dir() -> Path | None:
    """The shipped browser_extension/ dir when frozen, else None
    (Mac Phase 7, frozen layout).

    The __file__-relative path below is only right for source
    runs: a frozen module's __file__ is _MEIPASS/<module path>,
    so parent.parent.parent lands on _internal/voice_assistant
    (Windows) or Contents/Frameworks/voice_assistant (Mac) —
    and browser_extension/ lives beside the package, not inside
    it. On a frozen build the shipped directory is therefore
    _MEIPASS/browser_extension on Windows (_MEIPASS IS the
    _internal tree there) and _MEIPASS/_internal/
    browser_extension on a macOS .app bundle (_MEIPASS is
    Contents/Frameworks; _internal is a cross-linked subdir —
    PyInstaller 6.22.3 BUNDLE layout, verified from its source).
    Without this branch, load_store_ids() and dev_extension_id()
    silently found nothing in ANY frozen build, and
    register_browser_host() refused to write a manifest with no
    origin — the browser route was dead on first run frozen.
    """
    if not getattr(sys, "frozen", False):
        return None
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return None
    base = Path(meipass)
    if sys.platform == "darwin":
        base = base / "_internal"
    return base / "browser_extension"


def _manifest_path(manifest_path=None) -> Path:
    if manifest_path is not None:
        return Path(manifest_path)
    frozen = _frozen_browser_extension_dir()
    if frozen is not None:
        return frozen / "manifest.json"
    return (Path(__file__).resolve().parent.parent.parent
            / "browser_extension" / "manifest.json")


def _config_path(config_path=None) -> Path:
    if config_path is not None:
        return Path(config_path)
    frozen = _frozen_browser_extension_dir()
    if frozen is not None:
        return frozen / "extension_ids.json"
    return (Path(__file__).resolve().parent.parent.parent
            / "browser_extension" / "extension_ids.json")


def dev_extension_id(manifest_path=None) -> str | None:
    """The id derived from the dev manifest's ``"key"``, or None
    when the manifest has no usable key (store builds strip it)."""
    try:
        data = json.loads(_manifest_path(manifest_path).read_text(
            encoding="utf-8"))
    except Exception:  # noqa: BLE001 — unreadable manifest: no id
        return None
    if not isinstance(data, dict):
        return None
    return extension_id_from_key(data.get("key"))


def load_store_ids(config_path=None) -> dict:
    """The shipped store-assigned ids: ``{"chrome": id|None,
    "edge": id|None, "firefox": id|None}``. Missing file, bad
    JSON, or invalid ids all read as None for that browser —
    never a crash, never a bad id. The Firefox value is a gecko
    id (``name@host``), not a 32-letter id, so it is only
    checked for non-empty text."""
    ids = {"chrome": None, "edge": None, "firefox": None}
    try:
        data = json.loads(_config_path(config_path).read_text(
            encoding="utf-8"))
    except Exception:  # noqa: BLE001 — no config yet: all None
        return ids
    if not isinstance(data, dict):
        return ids
    for browser in ("chrome", "edge"):
        value = data.get(browser)
        if is_valid_chrome_extension_id(value):
            ids[browser] = value
    firefox = data.get("firefox")
    if isinstance(firefox, str) and firefox.strip():
        ids["firefox"] = firefox.strip()
    return ids


def resolve_extension_ids(explicit=None, manifest_path=None,
                          config_path=None) -> dict:
    """The extension id per browser, in resolution order:
    explicit argument (a dict, or a single id string meaning
    Chrome) > shipped store config > dev id from the manifest
    ``"key"`` (same unpacked extension in Chrome and Edge, so
    the dev id is the fallback for both). Returns
    ``{"chrome": id|None, "edge": id|None, "firefox": id|None}``."""
    ids = load_store_ids(config_path=config_path)
    dev_id = dev_extension_id(manifest_path=manifest_path)
    for browser in ("chrome", "edge"):
        if not ids[browser] and dev_id:
            ids[browser] = dev_id
    if explicit is not None:
        if isinstance(explicit, str):
            if is_valid_chrome_extension_id(explicit):
                ids["chrome"] = explicit
        elif isinstance(explicit, dict):
            for browser in ("chrome", "edge"):
                value = explicit.get(browser)
                if is_valid_chrome_extension_id(value):
                    ids[browser] = value
            firefox = explicit.get("firefox")
            if isinstance(firefox, str) and firefox.strip():
                ids["firefox"] = firefox.strip()
    return ids


def allowed_origins_for(ids) -> list:
    """The ``allowed_origins`` entries for an ids dict:
    ``chrome-extension://<id>/`` for Chrome/Edge,
    ``moz-extension://<id>/`` for Firefox. Empty when no id
    is known for any browser."""
    origins = []
    for browser in ("chrome", "edge"):
        ext_id = (ids or {}).get(browser)
        if is_valid_chrome_extension_id(ext_id):
            origins.append(f"chrome-extension://{ext_id}/")
    firefox = (ids or {}).get("firefox")
    if isinstance(firefox, str) and firefox.strip():
        origins.append(f"moz-extension://{firefox.strip()}/")
    return origins
