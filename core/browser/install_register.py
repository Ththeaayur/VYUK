"""Install registration helper (click-anywhere Batch 1, Plan 9 §1.2, M-10/R-23).

Own code — nothing adopted (Parent-ruled (licence, 2026-11-14)).

Writes the Windows registry keys the native-messaging host needs.
No NativeMessagingHosts key exists in the tree today — these are NEW
writes:

- ``HKCU\\Software\\Google\\Chrome\\NativeMessagingHosts\\<name>`` and
  ``HKCU\\Software\\Microsoft\\Edge\\NativeMessagingHosts\\<name>`` —
  each key's default value is the path of the host manifest JSON file,
  which names the launcher exe (``host_launcher.exe``), the extension
  id in ``allowed_origins`` and ``"type": "stdio"``.
- ``HKCU\\Software\\VYUK\\BrowserHost`` value ``PythonPath`` — the
  interpreter path ONLY (the C stub reads it to spawn
  ``python.exe -m core.browser.bridge_host``); re-written on every
  VYUK start alongside the re-registration. Frozen, there is no
  ``python.exe`` in the bundle, so the value is the VYUK exe
  itself and ``main.py`` honours the ``-m core.browser.bridge_host``
  dispatch before any Qt import (Tier 5 C-H7).

CALL SITE (not wired here — the parent does integration): the
installer entry points call :func:`register_browser_host` at install,
and VYUK's startup calls it again on every start (re-registration).
Re-registration failure is best-effort: this module returns
``(False, reason)`` and the caller logs a line + raises a
doctor-page warning; VYUK still starts, and the extension route
reports "host not registered" on first use.

All Windows-only code paths are guarded by ``sys.platform``: on any
other platform the functions return ``(False, "Windows-only ...")``
without touching anything.
"""

import json
import os
import sys
from pathlib import Path

HOST_NAME = "com.vyuk.browser_host"
_BROWSER_HOST_KEY = r"Software\VYUK\BrowserHost"
_CHROME_KEY = rf"Software\Google\Chrome\NativeMessagingHosts\{HOST_NAME}"
_EDGE_KEY = rf"Software\Microsoft\Edge\NativeMessagingHosts\{HOST_NAME}"


def default_python_path() -> str:
    """The running interpreter — the value written as ``PythonPath``.

    Frozen, ``sys.executable`` is the VYUK exe itself (no
    ``python.exe`` is bundled — ``installer/vyuk.spec`` collects
    none, Tier 5 C-H7). That is correct, not a bug: ``main.py``
    honours a ``-m core.browser.bridge_host`` argv dispatch
    BEFORE any Qt import, so the frozen exe itself serves as the
    bridge host when the launcher spawns it that way. The value
    is therefore the exe path in both cases — the interpreter in
    dev, the dispatching exe when frozen."""
    return sys.executable


def host_manifest(host_name: str, launcher_path, extension_id=None,
                  extension_ids=None, allowed_origins=None) -> dict:
    """The native-messaging host manifest Chrome/Edge read.

    ``extension_id`` is one Chrome/Edge id; ``extension_ids`` is
    the per-browser dict from ``core.browser.extension_ids``
    (Chrome + Edge + Firefox); ``allowed_origins`` is an explicit
    origin list (used to PRESERVE the origins already on disk —
    see :func:`register_browser_host`). Origins are built from
    whichever of those is given, in that order. An empty
    ``allowed_origins`` accepts no extension — callers must
    never write one (see :func:`register_browser_host`).
    """
    if allowed_origins is not None:
        origins = [str(o) for o in allowed_origins if str(o).strip()]
    elif extension_ids is not None:
        from .extension_ids import allowed_origins_for
        origins = allowed_origins_for(extension_ids)
    else:
        origins = ([f"chrome-extension://{extension_id}/"]
                   if extension_id else [])
    return {
        "name": host_name,
        "description": "VYUK browser host (native messaging)",
        "path": str(launcher_path),
        "type": "stdio",
        "allowed_origins": origins,
    }


def _read_existing_origins(manifest_path) -> list:
    """The ``allowed_origins`` already on disk at ``manifest_path``,
    or [] when the file is absent, unreadable, or has none."""
    try:
        data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — absent/corrupt: no origins
        return []
    if not isinstance(data, dict):
        return []
    origins = data.get("allowed_origins") or []
    return [str(o) for o in origins if isinstance(o, str) and o.strip()]


def resolve_host_manifest(host_name, launcher_path, extension_id=None,
                          extension_ids=None, manifest_path=None):
    """The manifest dict to write, without touching anything.

    Resolution order (Tier 5 C-H6): explicit id(s) > shipped
    store config + dev manifest ``"key"`` (see
    ``core.browser.extension_ids.resolve_extension_ids``) >
    the origins already on disk at ``manifest_path`` (a rewrite
    must never clobber a working manifest). Returns
    ``(manifest, origins, note)`` where ``note`` names where the
    origins came from. When NO origin is knowable anywhere,
    ``origins`` is [] and the caller must refuse to write the
    manifest — a manifest with no allowed origin accepts no
    extension, so writing one is worse than writing nothing.
    This is pure (no winreg, no file writes) so it is testable
    on any platform."""
    from .extension_ids import resolve_extension_ids
    if extension_ids is not None:
        ids = resolve_extension_ids(explicit=extension_ids)
    elif extension_id is not None:
        ids = resolve_extension_ids(explicit=extension_id)
    else:
        ids = resolve_extension_ids()
    from .extension_ids import allowed_origins_for
    origins = allowed_origins_for(ids)
    note = "resolved extension id(s)"
    if not origins and manifest_path is not None:
        origins = _read_existing_origins(manifest_path)
        if origins:
            note = "preserved existing allowed_origins (no id resolvable)"
    manifest = host_manifest(host_name, launcher_path,
                             allowed_origins=origins)
    return manifest, origins, note


def _write_manifest_file(manifest: dict, manifest_path) -> Path:
    path = Path(manifest_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def register_browser_host(python_path=None, launcher_path=None,
                          extension_id=None, extension_ids=None,
                          host_name=HOST_NAME,
                          manifest_dir=None):
    """Register the native host (install step + every VYUK start).

    Writes the Chrome + Edge NativeMessagingHosts keys (pointing at
    the manifest file), the manifest file itself, and
    ``HKCU\\Software\\VYUK\\BrowserHost`` / ``PythonPath``.

    The manifest NEVER gets an empty ``allowed_origins`` (Tier 5
    C-H6 — every runtime registration used to rewrite it with
    ``[]``, so no extension could ever connect): ids resolve
    explicit > shipped store config > dev manifest ``"key"``,
    and when none resolves the origins already on disk are
    preserved. When no origin is knowable anywhere, nothing is
    written and ``(False, reason)`` is returned — a manifest
    with no allowed origin accepts no extension, so writing one
    is worse than writing nothing.

    Returns ``(True, message)`` on success, ``(False, reason)`` on
    failure — including on non-Windows platforms, where nothing is
    written. Failure is best-effort for the caller (log + doctor
    warning; VYUK still starts).
    """
    if sys.platform != "win32":
        return False, "browser host registration is Windows-only"
    try:
        import winreg
    except ImportError:
        return False, "winreg unavailable on this platform"
    python_path = python_path or default_python_path()
    if getattr(sys, "frozen", False):
        install_root = Path(sys.executable).resolve().parent
    else:
        install_root = Path(__file__).resolve().parent.parent.parent
    launcher = Path(launcher_path) if launcher_path else (
        install_root / "browser_extension" / "host_launcher.exe")
    manifest_dir = Path(manifest_dir) if manifest_dir else (
        install_root / "browser_extension")
    manifest_path = manifest_dir / f"{host_name}.json"
    manifest, origins, note = resolve_host_manifest(
        host_name, launcher, extension_id=extension_id,
        extension_ids=extension_ids, manifest_path=manifest_path)
    if not origins:
        return False, (
            "refusing to write the browser host manifest with no "
            "allowed origin — no extension id is known (no store "
            "id in browser_extension/extension_ids.json, no dev "
            "key in browser_extension/manifest.json, and no "
            "origins in the existing manifest); no extension could "
            "connect to such a manifest")
    try:
        _write_manifest_file(manifest, manifest_path)
        for key_path in (_CHROME_KEY, _EDGE_KEY):
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(manifest_path))
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _BROWSER_HOST_KEY) as key:
            winreg.SetValueEx(key, "PythonPath", 0, winreg.REG_SZ, str(python_path))
    except OSError as exc:
        return False, f"browser host registration failed: {exc}"
    return True, (
        f"browser host registered ({host_name}; manifest {manifest_path}; "
        f"PythonPath {python_path}; origins via {note}: "
        f"{', '.join(origins)})")


def read_python_path():
    """Read back ``HKCU\\Software\\VYUK\\BrowserHost`` / ``PythonPath``.
    Returns the path string, or None when absent (the C stub then
    exits with the named error "host not registered")."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _BROWSER_HOST_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, "PythonPath")
            return str(value)
    except (ImportError, OSError):
        return None
