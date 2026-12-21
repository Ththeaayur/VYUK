"""Install registration helper (click-anywhere Batch 1, Plan 9 §1.2, M-10/R-23).

Own code — nothing adopted (Parent-ruled (licence, 2026-11-14)).

Windows: writes the registry keys the native-messaging host needs.
No NativeMessagingHosts key exists in the tree today — these are NEW
writes:

- ``HKCU\\Software\\Google\\Chrome\\NativeMessagingHosts\\<name>`` and
  ``HKCU\\Software\\Microsoft\\Edge\\NativeMessagingHosts\\<name>`` —
  each key's default value is the path of the host manifest JSON file,
  which names the launcher exe (``host_launcher.exe``), the extension
  id in ``allowed_origins`` and ``"type": "stdio"``.
- ``HKCU\\Software\\Mozilla\\NativeMessagingHosts\\<name>`` — Firefox
  reads the same shape of key, but its manifest carries
  ``allowed_extensions`` (gecko ids), not ``allowed_origins``, so it
  points at a second manifest file (``<name>.firefox.json``) beside
  the Chrome/Edge one. A browser with no knowable id gets no key and
  no manifest; registration succeeds when at least one browser is
  registered, and re-running it rewrites the same keys and files.
- ``HKCU\\Software\\VYUK\\BrowserHost`` value ``PythonPath`` — the
  interpreter path ONLY (the C stub reads it to spawn
  ``python.exe -m core.browser.bridge_host``); re-written on every
  VYUK start alongside the re-registration. Frozen, there is no
  ``python.exe`` in the bundle, so the value is the VYUK exe
  itself and ``main.py`` honours the ``-m core.browser.bridge_host``
  dispatch before any Qt import (Tier 5 C-H7).

macOS (Mac Phase 5): the same registration, without a registry.
Chrome/Edge/Firefox each read a manifest JSON from their own
NativeMessagingHosts dir under ``~/Library/Application Support/``:

- Chrome: ``Google/Chrome/NativeMessagingHosts/<name>.json``
- Edge: ``Microsoft Edge/NativeMessagingHosts/<name>.json``
- Firefox: ``Mozilla/NativeMessagingHosts/<name>.json`` — Firefox
  manifests carry ``allowed_extensions`` (gecko ids), not
  ``allowed_origins``.

The interpreter path lives in a JSON config instead of a registry
value: ``~/Library/Application Support/VYUK/browser_host.json``
(``{"python_path": ..., "install_root": ..., "frozen": bool,
"launcher": ...}``) — the Mac launcher twin
(``browser_extension/host_launcher_mac.c``) reads it to spawn the
frozen ``vyuk`` (or ``python3 -m core.browser.bridge_host`` from
source). No registry read is ported; the ``.exe`` is not shipped
on Mac.

The manifest NEVER gets an empty ``allowed_origins`` (Tier 5 C-H6 —
every runtime registration used to rewrite it with ``[]``, so no
extension could ever connect): ids resolve explicit > shipped
store config > dev manifest ``"key"`` (see
``core.browser.extension_ids``), and when none resolves the origins
already on disk are preserved. When no origin is knowable anywhere,
nothing is written and ``(False, reason)`` is returned — a manifest
with no allowed origin accepts no extension, so writing one is
worse than writing nothing. On macOS the same rule applies per
browser: a browser with no knowable origin keeps its existing
manifest (or gets none); registration succeeds when at least one
browser manifest + the launcher config are written.

CALL SITE (not wired here — the parent does integration): the
installer entry points call :func:`register_browser_host` at install,
and VYUK's startup calls it again on every start (re-registration).
Re-registration failure is best-effort: this module returns
``(False, reason)`` and the caller logs a line + raises a
doctor-page warning; VYUK still starts, and the extension route
reports "host not registered" on first use.
"""

import json
import os
import re
import sys
import tempfile
from pathlib import Path

HOST_NAME = "com.vyuk.browser_host"
_BROWSER_HOST_KEY = r"Software\VYUK\BrowserHost"
_CHROME_KEY = rf"Software\Google\Chrome\NativeMessagingHosts\{HOST_NAME}"
_EDGE_KEY = rf"Software\Microsoft\Edge\NativeMessagingHosts\{HOST_NAME}"
_FIREFOX_KEY = rf"Software\Mozilla\NativeMessagingHosts\{HOST_NAME}"

# macOS (Phase 5): NativeMessagingHosts dirs, relative to
# ~/Library/Application Support. Chrome and Edge read only their
# own dir, so each gets its own manifest file (unlike Windows,
# where one file serves both registry keys).
_DARWIN_MANIFEST_DIRS = {
    "chrome": ("Google", "Chrome", "NativeMessagingHosts"),
    "edge": ("Microsoft Edge", "NativeMessagingHosts"),
    "firefox": ("Mozilla", "NativeMessagingHosts"),
}
# macOS (Phase 5): the launcher config — the registry's replacement.
_DARWIN_CONFIG_DIR = ("VYUK",)
_DARWIN_CONFIG_NAME = "browser_host.json"
_DARWIN_LAUNCHER_NAME = "host_launcher"


def default_python_path() -> str:
    """The running interpreter — the value written as ``PythonPath``.

    Frozen, ``sys.executable`` is the VYUK exe itself (no
    ``python.exe`` is bundled — ``installer/vyuk.spec`` collects
    none, Tier 5 C-H7; on macOS the frozen binary is the .app's
    ``Contents/MacOS/vyuk``). That is correct, not a bug:
    ``main.py`` honours a ``-m core.browser.bridge_host`` argv
    dispatch BEFORE any Qt import, so the frozen exe itself
    serves as the bridge host when the launcher spawns it that
    way. The value is therefore the exe path in both cases — the
    interpreter in dev, the dispatching exe when frozen."""
    return sys.executable


_ORIGIN_RE = re.compile(r"^chrome-extension://[a-p]{32}/$")
_EXTENSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._-]{0,127}$")


def _valid_origins(values) -> list:
    if not isinstance(values, list):
        return []
    out = []
    for value in values:
        if isinstance(value, str) and _ORIGIN_RE.match(value) \
                and value not in out:
            out.append(value)
    return out


def _valid_extensions(values) -> list:
    if not isinstance(values, list):
        return []
    out = []
    for value in values:
        if isinstance(value, str) and _EXTENSION_RE.match(value) \
                and value not in out:
            out.append(value)
    return out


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
        origins = _valid_origins(allowed_origins)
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


def firefox_host_manifest(host_name: str, launcher_path,
                          firefox_id=None, allowed_extensions=None) -> dict:
    """The native-messaging host manifest Firefox reads.

    Firefox manifests carry ``allowed_extensions`` (gecko ids,
    e.g. ``vyuk-browser-bridge@ththeaayur.github.io``), not
    ``allowed_origins``. ``allowed_extensions`` is an explicit
    list (used to PRESERVE the extensions already on disk);
    otherwise it is built from ``firefox_id``. An empty list
    accepts no extension — callers must never write one.
    """
    if allowed_extensions is not None:
        extensions = _valid_extensions(allowed_extensions)
    else:
        extensions = _valid_extensions(
            [firefox_id] if firefox_id else [])
    return {
        "name": host_name,
        "description": "VYUK browser host (native messaging)",
        "path": str(launcher_path),
        "type": "stdio",
        "allowed_extensions": extensions,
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
    return _valid_origins(data.get("allowed_origins"))


def _read_existing_moz_extensions(manifest_path) -> list:
    try:
        data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    origins = data.get("allowed_origins")
    if not isinstance(origins, list):
        return []
    out = []
    for origin in origins:
        if isinstance(origin, str) and origin.startswith(
                "moz-extension://") and origin.endswith("/"):
            candidate = origin[len("moz-extension://"):-1]
            if _valid_extensions([candidate]) \
                    and candidate not in out:
                out.append(candidate)
    return out


def _read_existing_extensions(manifest_path) -> list:
    """The ``allowed_extensions`` already on disk at
    ``manifest_path``, or [] when absent/unreadable/none."""
    try:
        data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — absent/corrupt: none
        return []
    if not isinstance(data, dict):
        return []
    return _valid_extensions(data.get("allowed_extensions"))


def _resolve_ids(extension_id=None, extension_ids=None):
    from .extension_ids import resolve_extension_ids
    if extension_ids is not None:
        return resolve_extension_ids(explicit=extension_ids)
    if extension_id is not None:
        return resolve_extension_ids(explicit=extension_id)
    return resolve_extension_ids()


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
    ids = _resolve_ids(extension_id=extension_id,
                       extension_ids=extension_ids)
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


def _write_json_file(data: dict, path) -> Path:
    """Write ``data`` as JSON, atomically (tmp + replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2) + "\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def _write_manifest_file(manifest: dict, manifest_path) -> Path:
    return _write_json_file(manifest, manifest_path)


# -- macOS (Phase 5) -------------------------------------------------

def _darwin_app_support() -> Path:
    """``~/Library/Application Support`` (``Path.home()`` reads
    $HOME, so tests can point it at a tmp dir)."""
    return Path.home() / "Library" / "Application Support"


def darwin_manifest_dir(browser: str, home=None) -> Path:
    """The NativeMessagingHosts dir for ``browser`` on macOS
    (``chrome`` / ``edge`` / ``firefox``). Raises ValueError
    for an unknown browser."""
    try:
        parts = _DARWIN_MANIFEST_DIRS[browser]
    except KeyError:
        raise ValueError(f"unknown browser for macOS host manifest: {browser!r}")
    base = Path(home) if home is not None else _darwin_app_support()
    return base.joinpath(*parts)


def darwin_config_path(home=None) -> Path:
    """The launcher config path on macOS — the registry's
    replacement (``~/Library/Application Support/VYUK/`` +
    ``browser_host.json``)."""
    base = Path(home) if home is not None else _darwin_app_support()
    return base.joinpath(*_DARWIN_CONFIG_DIR, _DARWIN_CONFIG_NAME)


def darwin_launcher_path(install_root, frozen=False, launcher_path=None):
    """The Mac launcher binary for a manifest's ``"path"``.

    From source: ``<install_root>/browser_extension/host_launcher``.
    Frozen (.app, Phase 7 layout): the launcher lives in the
    spec's browser_extension datas, which PyInstaller 6.22.3
    BUNDLE places at ``Contents/Resources/_internal/
    browser_extension/`` — reachable from the frozen exe as
    ``Contents/Frameworks/_internal/browser_extension/`` through
    the BUNDLE cross-link (sys._MEIPASS is Contents/Frameworks
    in a .app bundle; _internal is a cross-linked subdir of it).
    So from the frozen exe's dir (``Contents/MacOS``) the first
    candidate is the _internal path, with the two Phase 5
    relayout candidates (``../Resources/browser_extension/``,
    for a workflow that moves the directory out of _internal
    the way the Windows workflow does, and
    ``browser_extension/`` under ``MacOS``) as fallbacks. The
    first candidate that exists wins; when none exists the first
    candidate is returned (the manifest still names it — the
    launcher lands with the .app at install time, Phase 7).
    ``launcher_path`` overrides everything.
    """
    if launcher_path:
        return Path(launcher_path)
    root = Path(install_root)
    if frozen:
        macos_dir = Path(sys.executable).resolve().parent
        candidates = [
            macos_dir.parent / "Frameworks" / "_internal"
            / "browser_extension" / _DARWIN_LAUNCHER_NAME,
            macos_dir.parent / "Resources" / "browser_extension"
            / _DARWIN_LAUNCHER_NAME,
            macos_dir / "browser_extension" / _DARWIN_LAUNCHER_NAME,
        ]
        for cand in candidates:
            if cand.is_file():
                return cand
        return candidates[0]
    return root / "browser_extension" / _DARWIN_LAUNCHER_NAME


def read_browser_host_config(home=None):
    """The macOS launcher config dict, or None when absent /
    unreadable / not a JSON object. macOS only — on Windows the
    config lives in the registry (see :func:`read_python_path`).
    """
    if sys.platform != "darwin":
        return None
    try:
        data = json.loads(
            darwin_config_path(home=home).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — absent/corrupt: no config
        return None
    return data if isinstance(data, dict) else None


def _register_darwin(python_path, launcher_path, extension_id,
                     extension_ids, host_name, install_root, frozen):
    """The macOS half of :func:`register_browser_host`.

    Writes one manifest per browser (Chrome + Edge with
    ``allowed_origins``, Firefox with ``allowed_extensions``)
    and the launcher config JSON. Per browser, origins resolve
    explicit > shipped store config > dev manifest ``"key"``;
    when none resolves, the origins already on disk for that
    browser are preserved; a browser with no knowable origin
    gets no manifest. Nothing is written at all when NO browser
    has an origin — the same rule as Windows.
    """
    ids = _resolve_ids(extension_id=extension_id,
                       extension_ids=extension_ids)
    launcher = darwin_launcher_path(install_root, frozen=frozen,
                                    launcher_path=launcher_path)
    written = []
    skipped = []
    try:
        for browser in ("chrome", "edge"):
            ext_id = ids.get(browser)
            manifest_path = (darwin_manifest_dir(browser)
                             / f"{host_name}.json")
            if ext_id:
                origins = [f"chrome-extension://{ext_id}/"]
                note = "resolved extension id(s)"
            else:
                origins = _read_existing_origins(manifest_path)
                note = ("preserved existing allowed_origins "
                        "(no id resolvable)") if origins else ""
            if not origins:
                skipped.append(browser)
                continue
            _write_json_file(
                host_manifest(host_name, launcher,
                              allowed_origins=origins),
                manifest_path)
            written.append(f"{browser} {manifest_path} ({note})")
        firefox_id = ids.get("firefox")
        fx_path = darwin_manifest_dir("firefox") / f"{host_name}.json"
        if _valid_extensions([firefox_id] if firefox_id else []):
            extensions = _valid_extensions([firefox_id])
            note = "resolved extension id(s)"
        else:
            extensions = _read_existing_extensions(fx_path)
            note = ("preserved existing allowed_extensions "
                    "(no id resolvable)") if extensions else ""
        if extensions:
            _write_json_file(
                firefox_host_manifest(host_name, launcher,
                                      allowed_extensions=extensions),
                fx_path)
            written.append(f"firefox {fx_path} ({note})")
        else:
            skipped.append("firefox")
    except OSError as exc:
        return False, f"browser host registration failed: {exc}"
    if not written:
        return False, (
            "refusing to write the browser host manifest with no "
            "allowed origin — no extension id is known (no store "
            "id in browser_extension/extension_ids.json, no dev "
            "key in browser_extension/manifest.json, and no "
            "origins in the existing manifests); no extension could "
            "connect to such a manifest")
    config = {
        "python_path": str(python_path),
        "install_root": str(install_root),
        "frozen": bool(frozen),
        "launcher": str(launcher),
        "host_name": host_name,
    }
    try:
        _write_json_file(config, darwin_config_path())
    except OSError as exc:
        return False, f"browser host registration failed: {exc}"
    detail = "; ".join(written)
    if skipped:
        detail += f"; skipped (no id): {', '.join(skipped)}"
    return True, (
        f"browser host registered ({host_name}; {detail}; "
        f"launcher config {darwin_config_path()}; "
        f"PythonPath {python_path})")


def register_browser_host(python_path=None, launcher_path=None,
                          extension_id=None, extension_ids=None,
                          host_name=HOST_NAME,
                          manifest_dir=None):
    """Register the native host (install step + every VYUK start).

    Windows: writes the Chrome + Edge NativeMessagingHosts keys
    (pointing at the ``allowed_origins`` manifest file), the
    Mozilla NativeMessagingHosts key (pointing at the separate
    ``allowed_extensions`` Firefox manifest file), both manifest
    files, and ``HKCU\\Software\\VYUK\\BrowserHost`` /
    ``PythonPath``. A browser with no knowable id is skipped;
    at least one browser must register.

    macOS: writes one manifest per browser under
    ``~/Library/Application Support/`` (Chrome + Edge with
    ``allowed_origins``, Firefox with ``allowed_extensions``)
    and the launcher config JSON under
    ``~/Library/Application Support/VYUK/``. No registry, no
    ``.exe``.

    A manifest NEVER gets an empty allowlist (Tier 5 C-H6 —
    every runtime registration used to rewrite it with ``[]``,
    so no extension could ever connect): ids resolve explicit >
    shipped store config > dev manifest ``"key"``, and when
    none resolves for a browser the allowlist already on disk
    for that browser is preserved. When no id is knowable for
    any browser, nothing is written and ``(False, reason)`` is
    returned — a manifest with no allowed extension accepts
    nothing, so writing one is worse than writing nothing.

    Returns ``(True, message)`` on success, ``(False, reason)`` on
    failure — including on unsupported platforms, where nothing is
    written. Failure is best-effort for the caller (log + doctor
    warning; VYUK still starts).
    """
    if sys.platform == "darwin":
        python_path = python_path or default_python_path()
        frozen = getattr(sys, "frozen", False)
        if frozen:
            install_root = Path(sys.executable).resolve().parent
        else:
            install_root = Path(__file__).resolve().parent.parent.parent
        return _register_darwin(
            python_path, launcher_path, extension_id, extension_ids,
            host_name, install_root, frozen)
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
    firefox_manifest_path = manifest_dir / f"{host_name}.firefox.json"
    ids = _resolve_ids(extension_id=extension_id,
                       extension_ids=extension_ids)
    from .extension_ids import is_valid_chrome_extension_id
    origins = [f"chrome-extension://{ids[browser]}/"
               for browser in ("chrome", "edge")
               if is_valid_chrome_extension_id(ids.get(browser))]
    note = "resolved extension id(s)"
    existing_origins = _read_existing_origins(manifest_path)
    if not origins:
        origins = [origin for origin in existing_origins
                   if origin.startswith("chrome-extension://")]
        if origins:
            note = "preserved existing allowed_origins (no id resolvable)"
    firefox_id = ids.get("firefox")
    if _valid_extensions([firefox_id] if firefox_id else []):
        extensions = _valid_extensions([firefox_id])
        firefox_note = "resolved extension id(s)"
    else:
        extensions = _read_existing_extensions(firefox_manifest_path)
        if not extensions:
            extensions = _read_existing_moz_extensions(manifest_path)
        firefox_note = ("preserved existing allowed_extensions "
                        "(no id resolvable)") if extensions else ""
    if not origins and not extensions:
        return False, (
            "refusing to write the browser host manifest with no "
            "allowed origin — no extension id is known (no store "
            "id in browser_extension/extension_ids.json, no dev "
            "key in browser_extension/manifest.json, and no "
            "origins in the existing manifest); no extension could "
            "connect to such a manifest")
    written = []
    skipped = []
    try:
        if origins:
            _write_manifest_file(
                host_manifest(host_name, launcher,
                              allowed_origins=origins),
                manifest_path)
            for key_path in (_CHROME_KEY, _EDGE_KEY):
                with winreg.CreateKey(
                        winreg.HKEY_CURRENT_USER, key_path) as key:
                    winreg.SetValueEx(key, "", 0, winreg.REG_SZ,
                                      str(manifest_path))
            written.append(
                f"chrome/edge manifest {manifest_path} ({note}: "
                f"{', '.join(origins)})")
        else:
            skipped.append("chrome/edge")
        if extensions:
            _write_manifest_file(
                firefox_host_manifest(
                    host_name, launcher,
                    allowed_extensions=extensions),
                firefox_manifest_path)
            with winreg.CreateKey(
                    winreg.HKEY_CURRENT_USER, _FIREFOX_KEY) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ,
                                  str(firefox_manifest_path))
            written.append(
                f"firefox manifest {firefox_manifest_path} "
                f"({firefox_note}: {', '.join(extensions)})")
        else:
            skipped.append("firefox")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _BROWSER_HOST_KEY) as key:
            winreg.SetValueEx(key, "PythonPath", 0, winreg.REG_SZ, str(python_path))
    except OSError as exc:
        return False, f"browser host registration failed: {exc}"
    detail = "; ".join(written)
    if skipped:
        detail += f"; skipped (no id): {', '.join(skipped)}"
    return True, (
        f"browser host registered ({host_name}; {detail}; "
        f"PythonPath {python_path})")


def read_python_path():
    """Read back the interpreter path the launcher spawns.

    Windows: ``HKCU\\Software\\VYUK\\BrowserHost`` / ``PythonPath``.
    macOS: ``python_path`` in the launcher config JSON under
    ``~/Library/Application Support/VYUK/``. Returns the path
    string, or None when absent (the C stub then exits with the
    named error "host not registered")."""
    if sys.platform == "darwin":
        config = read_browser_host_config()
        if config is None:
            return None
        value = config.get("python_path")
        return str(value) if value else None
    if sys.platform != "win32":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _BROWSER_HOST_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, "PythonPath")
            return str(value)
    except (ImportError, OSError):
        return None
