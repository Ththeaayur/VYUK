"""
Plugin System for Voice AI Assistant.
Discovers and loads .py plugin files from the plugins/ directory at startup.
Each plugin must expose a PLUGIN dict and a run() function.

Plugin template:
    # vyuk-plugin: capabilities=network,read
    PLUGIN = {
        "name": "my_skill",
        "description": "What this skill does",
        "parameters": {
            "type": "object",
            "properties": {
                "arg": {"type": "string", "description": "The argument"}
            },
            "required": ["arg"]
        }
    }

    def run(arg: str) -> str:
        return f"Result: {arg}"

Result convention: a result that reports live or changing
data says when it is from and where it came from — end with
"— as of HH:MM, via <source>" (see plugins/crypto_price.py
and plugins/stock_ticker.py). A result that acted on the
system verifies the outcome before claiming it.

------------------------------------------------------------------
Integrity & capability gating (v5.45, H19)
------------------------------------------------------------------
Three rules, all enforced BEFORE a plugin's code is executed:

(a) NAME COLLISION IS LOUD. A plugin whose PLUGIN name collides
    with a tool that already exists (a built-in, or an earlier
    plugin in the same scan) is SKIPPED with a loud error log —
    never silently overridden. discover_plugins() takes the
    caller's pre-plugin registry snapshot as `existing_names`;
    core/funnel/tools_handlers.py's load_plugins (ToolHandlersMixin, called by the tools singleton at startup) passes the registry as it stood
    before plugins loaded. (The one intentional in-product
    override — a later skills pack's screenshot_region replacing
    an earlier pack's inside register_all — does NOT go through
    this loader and is unaffected.)

(b) CAPABILITY DECLARATION. A plugin declares what it needs in a
    manifest comment near the top of the file:

        # vyuk-plugin: capabilities=network,read

    Vocabulary, mapped to the executor's existing gate classes
    (see capability_gate_class):
        read     pure read — ungated, stays free under taint
        network  sends model-chosen bytes out (egress class) —
                 ungated normally, gated under injection taint
        state    changes machine state — always human-gated
        input    injects keyboard/mouse input — always gated
        shell    runs commands — always gated
        write    writes files — always gated
        clipboard reads/writes the clipboard — always gated
    The gate class is the MOST conservative class implied by the
    declared set. NO declaration (or an unknown capability) gets
    the conservative default: gated like a state-changing tool.

(c) SHA-256 MANIFEST. plugins/plugins_hashes.json maps
    {filename: sha256-of-file-bytes}. The loader verifies each
    plugin file against it BEFORE exec_module; a mismatch or a
    missing entry REFUSES the load with a loud log — a plugin
    whose bytes changed since the manifest was made does not run.

    Regenerate the manifest after deliberately editing a plugin:

        python3 -c "from core.plugin_loader import \\
            regenerate_hash_manifest; regenerate_hash_manifest()"

    (run from the app root), or `python3 core/plugin_loader.py`
    from the app root, which does the same and prints the result.

    NOTE (v5.47, programme item 15): a regenerated manifest is
    UNSIGNED, and an unsigned manifest loads NO shipped plugin
    (rule (d) below) until the release step signs it with the
    offline key — packaging/sign_manifest.py --plugin-manifest.
    Regeneration is a development step, not a release step.

------------------------------------------------------------------
Plugin trust, two stores (v5.47, programme item 15)
[B-T1.8 + D-C17]
------------------------------------------------------------------
Rule (c) alone left the manifest itself unauthenticated: the
hash file sits BESIDE the plugins it vouches for, so anyone (or
anything) that could rewrite a plugin could rewrite its hash to
match and the loader would run it. Item 15 closes that with two
explicit trust stores:

(d1) THE SHIPPED STORE IS SIGNED. plugins/plugins_hashes.json
    now carries a detached Ed25519 signature in the sidecar
    plugins/plugins_hashes.json.sig — base64 of the 64-byte
    signature over the EXACT bytes of the manifest, the same
    format as the update feed (core/health/updater.py). Before any
    hash in the manifest is trusted, discover_plugins() verifies
    the signature against the public key pinned for the update
    feed (core/health/updater.py's PINNED_UPDATE_PUBLIC_KEY, reused —
    one release key signs both manifests). Unsigned manifest,
    missing sidecar, malformed sidecar, or a signature that
    does not verify -> every plugin the manifest LISTS refuses
    to load, with a loud log line naming the reason. The release
    kit produces the sidecar: packaging/sign_manifest.py
    --plugin-manifest (see packaging/README.md).

(d2) THE USER STORE IS OPT-IN. A plugin file present in
    plugins/ but NOT listed in the shipped manifest is a
    user-added plugin. It loads only after an explicit human
    opt-in through the trust-prompt seam:
    set_trust_prompt_handler(fn), where
    fn(filename, sha256, capabilities) -> bool — mirroring how
    core/confirm_gate.py registers its handler. No handler
    registered (headless runs, tests, the CLI) -> the plugin is
    REFUSED with a loud log; prompts are never auto-answered.
    On approval the loader pins {filename: sha256} into
    data/user_trusted_plugins.json (the user store). On later
    loads a user plugin whose hash still matches its pin loads
    without prompting; a changed hash prompts again (and a fresh
    approval re-pins the new hash). The loader NEVER writes to
    the shipped manifest from this path — user trust can only
    ever live in data/, where the updater never overwrites user
    data. Pins for files that have disappeared from disk are
    KEPT: they are harmless (a pin only ever vouches for exact
    bytes; a file that comes back byte-identical is the same
    code the user approved, and a changed file re-prompts), and
    pruning would silently forget a deliberate approval.

(d3) GOVERNING RULE when the two stores both mention a file:
    if the filename is LISTED in the shipped manifest, the
    shipped store's verdict governs — signature first, then
    hash — and the user store is never consulted for it. A
    tampered/unsigned shipped manifest therefore refuses its
    plugins even if the same filename also carries a user-store
    pin. The user store covers ONLY files the shipped manifest
    does not list. (If the manifest file itself is missing or
    unreadable there is no list to govern by, so — the pre-v5.47
    behaviour — EVERY plugin refuses.)

TRUST MODEL — DOCUMENTED ACCEPTANCE (10b ruling #21, 2026-12-05).
    Plugins run IN-PROCESS with full privileges: there is no
    out-of-process sandbox. That is a deliberate, documented
    acceptance, not an oversight — a sandbox is a separate
    architecture (IPC, serialization, a performance cost on every
    plugin call) and does not belong in a honesty triage. Trust
    rests on the three checks above: (c) the hash manifest,
    (d1) the Ed25519-signed shipped manifest, (d2) the user
    trust prompt + pins. Install plugins only from sources you
    trust; a plugin that passes all three checks is code you
    chose to run. Module names are namespaced (vyuk_plugin.<stem>)
    so a plugin file can never clobber a stdlib/app module in
    sys.modules — a plugin named json.py must not replace json.
"""

import ast
import base64
import copy
import inspect
import io
import tokenize
import hashlib
import importlib.util
import json
import re
import threading

from . import store_base
from .plain_errors import plain_error_text
import sys
import traceback
from pathlib import Path
from typing import Any

def _frozen_contents_dir() -> Path | None:
    """The PyInstaller _internal tree when frozen, else None
    (Mac Phase 7, frozen layout).

    sys._MEIPASS IS the _internal tree on Windows (onedir), but
    on a macOS .app bundle _MEIPASS is Contents/Frameworks and
    _internal is a cross-linked subdir of it (PyInstaller 6.22.3
    BUNDLE layout, verified from its source: building/osx.py +
    bootloader/src/pyi_main.c). Callers use this instead of
    deriving the tree from __file__: a frozen module's __file__
    is _MEIPASS/<module path> — with NO _internal segment —
    so __file__-relative lookups miss the datas on Mac (and,
    for browser_extension, on Windows too).
    """
    if not getattr(sys, "frozen", False):
        return None
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return None
    base = Path(meipass)
    if sys.platform == "darwin":
        base = base / "_internal"
    return base


_FROZEN_CONTENTS_DIR = _frozen_contents_dir()
PLUGINS_DIR = (
    _FROZEN_CONTENTS_DIR / "plugins"
    if _FROZEN_CONTENTS_DIR is not None
    else Path(__file__).resolve().parent.parent / "plugins"
)
try:
    from .config import DATA_DIR as _CONFIG_DATA_DIR
except Exception:  # noqa: BLE001 — no package context (bare script)
    try:
        from core.config import DATA_DIR as _CONFIG_DATA_DIR
    except Exception:  # noqa: BLE001 — bare script / alternate package name
        _CONFIG_DATA_DIR = None
# The user store lives in data/ (user territory: the updater
# never touches it, and the shipped manifest is never written by
# the loader). It follows core/config.py's DATA_DIR (Mac Phase 1:
# frozen builds use the platform app-data dir, never the bundle);
# the tree-relative path below is only the fallback when config
# cannot be imported (this file run as a bare script for manifest
# regeneration). Suites monkeypatch this constant to fixture data
# dirs, same as they patch PLUGINS_DIR.
DATA_DIR = (
    _CONFIG_DATA_DIR
    if _CONFIG_DATA_DIR is not None
    else Path(__file__).resolve().parent.parent / "data"
)

# Phase 10 item 10b (#19): the DATA_DIR above IS the shared
# core.config.DATA_DIR seam (imported, guarded for bare
# scripts), not a derivation from this file — the frozen-path
# fix (Tier 3/6: LOCALAPPDATA) must flow to the plugin trust
# store, or the store strands in the install tree on frozen
# builds. PLUGINS_DIR stays frozen-aware (Mac .app) above.
HASH_MANIFEST_NAME = "plugins_hashes.json"
# v5.47 (programme item 15): the shipped manifest's detached
# signature sidecar — "<manifest>.sig", base64 of the 64-byte
# Ed25519 signature over the manifest's exact bytes (the
# update-feed format, core/health/updater.py).
HASH_MANIFEST_SIG_NAME = HASH_MANIFEST_NAME + ".sig"
USER_TRUST_STORE_NAME = "user_trusted_plugins.json"

# ------------------------------------------------------------------
# Ed25519 verification for the shipped manifest (v5.47, item 15).
#
# The verifier is core/health/updater.py's pure-Python RFC 8032
# implementation — the same code that authenticates the update
# feed, with the same pinned public key: ONE offline release key
# signs both manifests (packaging/sign_manifest.py). The import
# is acyclic: updater imports only core/version, and nothing in
# updater imports plugin_loader or tools. plugin_loader resolves
# it relatively so the module works under every package name the
# app is imported by (voice_assistant.core.*, core.*).
#
# PINNED_UPDATE_PUBLIC_KEY is copied into THIS module's namespace
# at import and read fresh on every verification, so a suite can
# monkeypatch plugin_loader.PINNED_UPDATE_PUBLIC_KEY with a test
# keypair's public key (the updater documents the same seam on
# its own constant). If the import ever fails (e.g. this file run
# as a bare script for manifest regeneration), the verifier is
# None and verification FAILS CLOSED — shipped plugins refuse —
# rather than silently trusting an unsigned manifest.
# ------------------------------------------------------------------
try:
    from .health.updater import _ed25519_verify  # Phase 3 H1: moved to core/health/
    from .health.updater import PINNED_UPDATE_PUBLIC_KEY  # Phase 3 H1: moved to core/health/
except Exception:  # noqa: BLE001 — no package context (bare script)
    try:
        from core.health.updater import _ed25519_verify  # app-root context  # Phase 3 H1: moved to core/health/
        from core.health.updater import PINNED_UPDATE_PUBLIC_KEY  # Phase 3 H1: moved to core/health/
    except Exception:  # noqa: BLE001 — fail closed, see above
        _ed25519_verify = None
        PINNED_UPDATE_PUBLIC_KEY = b""

_CAPABILITY_LINE = re.compile(
    r"^#[ \t]*vyuk-plugin:[ \t]*capabilities[ \t]*=[ \t]*"
    r"([A-Za-z][A-Za-z, \t]*?)[ \t]*$",
    re.MULTILINE)

# Capability -> gate class, most-conservative wins (see docstring).
_CAPABILITY_CLASS = {
    "read": "read",
    "network": "egress",
    "state": "gated",
    "input": "gated",
    "shell": "gated",
    "write": "gated",
    "clipboard": "gated",
}
_CLASS_RANK = {"read": 0, "egress": 1, "gated": 2}


def parse_capabilities(text: str) -> list[str] | None:
    if not isinstance(text, str):
        return None
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    first_code_line = None
    for node in tree.body:
        if (isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            continue
        first_code_line = node.lineno
        break
    caps: list[str] = []
    try:
        tokens = tokenize.generate_tokens(
            io.StringIO(text).readline)
        for tok in tokens:
            if tok.type != tokenize.COMMENT:
                continue
            if (first_code_line is not None
                    and tok.start[0] >= first_code_line):
                continue
            match = _CAPABILITY_LINE.match(tok.string)
            if not match:
                continue
            for cap in match.group(1).split(","):
                cap = cap.strip().lower()
                if cap and cap not in caps:
                    caps.append(cap)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
    return caps or None


def capability_gate_class(capabilities) -> str:
    """The gate class for a declared capability list: "read",
    "egress" or "gated". No declaration, an empty list, or ANY
    unknown capability -> "gated" (the conservative default)."""
    if not capabilities:
        return "gated"
    worst = "read"
    for cap in capabilities:
        cls = _CAPABILITY_CLASS.get(str(cap).strip().lower())
        if cls is None:
            return "gated"
        if _CLASS_RANK[cls] > _CLASS_RANK[worst]:
            worst = cls
    return worst


PLUGIN_IMPORT_TIMEOUT_S = 10.0

_DERIVED_IMPORT_CAPS = {
    "socket": "network", "urllib": "network", "requests": "network",
    "httpx": "network", "http": "network", "ftplib": "network",
    "smtplib": "network", "poplib": "network", "imaplib": "network",
    "telnetlib": "network", "websocket": "network",
    "websockets": "network", "aiohttp": "network",
    "xmlrpc": "network", "ssl": "network",
    "subprocess": "shell", "pty": "shell",
    "pyautogui": "input", "pynput": "input", "keyboard": "input",
    "mouse": "input",
    "pyperclip": "clipboard", "win32clipboard": "clipboard",
    "shutil": "write",
    "ctypes": "state", "winreg": "state", "psutil": "state",
    "importlib": "state", "webbrowser": "network",
    "sqlite3": "write", "multiprocessing": "shell",
    "zipfile": "write", "tarfile": "write",
}
_DERIVED_CALL_CAPS = {
    "eval": "state", "exec": "state", "compile": "state",
    "__import__": "state", "input": "state",
    "getattr": "state", "globals": "state", "vars": "state",
    "locals": "state",
}
_DERIVED_ATTR_CAPS = {
    "write_text": "write", "write_bytes": "write",
    "unlink": "write", "rmtree": "write",
}
_DERIVED_QUALIFIED_CAPS = {
    ("os", "system"): "shell", ("os", "popen"): "shell",
    ("os", "execl"): "shell", ("os", "execv"): "shell",
    ("os", "execlp"): "shell", ("os", "execvp"): "shell",
    ("os", "spawnl"): "shell", ("os", "spawnv"): "shell",
    ("os", "remove"): "write", ("os", "unlink"): "write",
    ("os", "rename"): "write", ("os", "renames"): "write",
    ("os", "mkdir"): "write", ("os", "makedirs"): "write",
    ("os", "rmdir"): "write", ("os", "removedirs"): "write",
    ("os", "chmod"): "state", ("os", "chown"): "state",
    ("os", "kill"): "state", ("os", "truncate"): "write",
    ("importlib", "import_module"): "state",
    ("pathlib", "write_text"): "write",
}


def _open_mode_is_write(node) -> bool:
    mode = None
    if len(node.args) >= 2:
        mode = node.args[1]
    for keyword in node.keywords:
        if keyword.arg == "mode":
            mode = keyword.value
    if mode is None:
        return False
    if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
        return any(ch in mode.value for ch in "wax+")
    return True


def derived_capabilities(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return ["state"]
    derived = set()
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                aliases[alias.asname or root] = alias.name
                cap = _DERIVED_IMPORT_CAPS.get(root)
                if cap:
                    derived.add(cap)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            root = module.split(".")[0]
            cap = _DERIVED_IMPORT_CAPS.get(root)
            if cap:
                derived.add(cap)
            for alias in node.names:
                aliases[alias.asname or alias.name] = (
                    f"{module}.{alias.name}" if module else alias.name)
                qualified = _DERIVED_QUALIFIED_CAPS.get(
                    (root, alias.name))
                if qualified:
                    derived.add(qualified)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            cap = _DERIVED_ATTR_CAPS.get(node.attr)
            if cap:
                derived.add(cap)
            if isinstance(node.value, ast.Name):
                module = aliases.get(node.value.id, node.value.id)
                root = module.split(".")[0]
                qualified = _DERIVED_QUALIFIED_CAPS.get(
                    (root, node.attr))
                if qualified:
                    derived.add(qualified)
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                cap = _DERIVED_CALL_CAPS.get(func.id)
                if cap:
                    derived.add(cap)
                target = aliases.get(func.id, "")
                root, _, leaf = target.partition(".")
                qualified = _DERIVED_QUALIFIED_CAPS.get(
                    (root, leaf.rsplit(".", 1)[-1]))
                if qualified:
                    derived.add(qualified)
                if func.id == "open" and _open_mode_is_write(node):
                    derived.add("write")
            elif isinstance(func, ast.Attribute):
                if func.attr == "open" and _open_mode_is_write(node):
                    derived.add("write")
    return sorted(derived)


def effective_capabilities(text: str) -> list[str] | None:
    declared = parse_capabilities(text)
    derived = derived_capabilities(text)
    if declared is None and not derived:
        return None
    return sorted(set(declared or ()) | set(derived))


def effective_gate_class(declared, derived) -> str:
    classes = [capability_gate_class(declared)]
    if derived:
        classes.append(capability_gate_class(derived))
    return max(classes, key=lambda cls: _CLASS_RANK[cls])


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ------------------------------------------------------------------
# Gate C (master audit P2-1): manifest + name validation BEFORE
# import. The old order imported (executed) the plugin file and
# only then read its PLUGIN dict and collision-checked its name
# — a plugin whose name collided, or whose manifest was malformed,
# had ALREADY run its top-level code by the time it was refused.
# The fix reads the manifest from the file's AST without
# executing anything, and refuses before import on any failure.
# ------------------------------------------------------------------

#: Plugin names use the same shape as MCP server names.
_PLUGIN_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
try:
    from .version import VERSION as _VYUK_VERSION
    from .version import parse_version as _parse_version
    from .version import version_newer as _version_newer
except Exception:
    try:
        from core.version import VERSION as _VYUK_VERSION
        from core.version import parse_version as _parse_version
        from core.version import version_newer as _version_newer
    except Exception:
        _VYUK_VERSION = "0"
        _parse_version = lambda value: None
        _version_newer = lambda a, b: False


def static_plugin_meta(text: str) -> tuple[dict | None, str | None]:
    """The PLUGIN manifest read WITHOUT executing the file.

    Parses the source's AST and reads a top-level ``PLUGIN =
    {...}`` literal (a plain Assign or an AnnAssign). Returns
    (meta, None) with meta = {"name": ..., "description": ...}
    (description may be absent), or (None, reason) when the
    manifest cannot be determined statically.

    What counts as determinable, and what does not — decided
    explicitly, because "cannot determine" is itself a refusal:
    * no top-level PLUGIN assignment -> refused (nothing to
      collision-check);
    * more than one top-level PLUGIN assignment -> refused
      (ambiguous which one would win at runtime);
    * PLUGIN is not a static dict literal (built by a call, a
      comprehension, a conditional, or a later rebinding) ->
      refused (its runtime name is not the name that would be
      checked);
    * name missing, not a string, empty, or failing the name
      pattern -> refused.
    Description and parameters are NOT required here: the
    loader never required them (only a dict + a callable run),
    so requiring them now would refuse plugins that load
    today. They stay post-exec/registrar concerns. The name —
    the collision-checked field — is the security-critical
    one, and it is fully determined here."""
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return None, f"cannot parse the file (syntax error: {exc})"
    found = []
    for node in tree.body:
        targets: list = []
        value = None
        if isinstance(node, ast.Assign):
            targets = node.targets
            value = node.value
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target] if node.target is not None else []
            value = node.value
        else:
            continue
        if value is None:
            continue
        if any(isinstance(t, ast.Name) and t.id == "PLUGIN"
               for t in targets):
            found.append(value)
    if not found:
        return None, "no top-level PLUGIN assignment found"
    if len(found) > 1:
        return None, ("multiple top-level PLUGIN assignments — "
                       "ambiguous which one would win")
    value = found[0]
    if not isinstance(value, ast.Dict):
        return None, ("PLUGIN is not a static dict literal — its "
                       "name cannot be validated before import")
    try:
        literal = ast.literal_eval(value)
    except Exception:  # noqa: BLE001 — non-literal contents
        return None, ("PLUGIN dict is not a static literal — its "
                       "name cannot be validated before import")
    if not isinstance(literal, dict):
        return None, "PLUGIN is not a dict literal"
    name = literal.get("name")
    if not isinstance(name, str) or not name.strip():
        return None, "PLUGIN has no string 'name'"
    if not _PLUGIN_NAME_RE.match(name):
        return None, (f"PLUGIN name {name!r} is invalid — use "
                       "letters, digits, '_', '.' or '-'")
    description = literal.get("description")
    if description is not None and (
            not isinstance(description, str)
            or len(description) > 2000):
        return None, ("PLUGIN description must be text of at "
                       "most 2000 characters")
    parameters = literal.get("parameters")
    if parameters is not None:
        if not isinstance(parameters, dict):
            return None, "PLUGIN parameters must be a dict"
        if parameters.get("type", "object") != "object":
            return None, "PLUGIN parameters type must be object"
        properties = parameters.get("properties", {})
        if not isinstance(properties, dict) or not all(
                isinstance(k, str) and isinstance(v, dict)
                for k, v in properties.items()):
            return None, ("PLUGIN parameters properties must map "
                           "names to schema dicts")
        required = parameters.get("required", [])
        if (not isinstance(required, list) or not all(
                isinstance(r, str) for r in required)
                or not set(required) <= set(properties)):
            return None, ("PLUGIN parameters required must list "
                           "declared properties")
    for field in ("version", "min_vyuk"):
        value = literal.get(field)
        if value is not None and _parse_version(value) is None:
            return None, f"PLUGIN {field} is not a dotted-numeric version"
    min_vyuk = literal.get("min_vyuk")
    if min_vyuk is not None and _version_newer(min_vyuk, _VYUK_VERSION):
        return None, (f"PLUGIN needs VYUK {min_vyuk} or newer; "
                       f"this is {_VYUK_VERSION}")
    return {"name": name, "description": description}, None


def load_hash_manifest(plugins_dir: Path | None = None) -> dict | None:
    """The {filename: sha256} manifest, or None when the manifest
    file is missing/unreadable (which refuses every plugin —
    see discover_plugins). NOTE (v5.47, programme item 15): a
    non-None return only means the manifest PARSED; its hashes
    are trusted only after verify_shipped_manifest_signature()
    passes over the same directory."""
    directory = plugins_dir or PLUGINS_DIR
    try:
        data = json.loads(
            (directory / HASH_MANIFEST_NAME).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return data if isinstance(data, dict) else None


def verify_shipped_manifest_signature(
        plugins_dir: Path | None = None) -> tuple[bool, str]:
    """(True, "") when the shipped manifest in `plugins_dir` is
    authentically signed, else (False, reason) naming exactly
    why not (v5.47, programme item 15, rule (d1)).

    Reads the manifest's EXACT bytes and the detached signature
    in plugins_hashes.json.sig (base64 of the 64-byte Ed25519
    signature, the update-feed format) and verifies against
    PINNED_UPDATE_PUBLIC_KEY — this module's copy of the key
    pinned in core/health/updater.py, read fresh here so suites can
    monkeypatch it. Never raises: every failure is a refusal
    reason, and every refusal is fail-closed."""
    directory = plugins_dir or PLUGINS_DIR
    manifest_path = directory / HASH_MANIFEST_NAME
    sig_path = directory / HASH_MANIFEST_SIG_NAME
    try:
        manifest_bytes = manifest_path.read_bytes()
    except Exception:  # noqa: BLE001
        return False, f"hash manifest {manifest_path} is missing " \
                      f"or unreadable"
    try:
        sig_text = sig_path.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        return False, f"signature sidecar {sig_path.name} is " \
                      f"missing or unreadable (unsigned manifest)"
    try:
        signature = base64.b64decode(sig_text, validate=True)
    except Exception:  # noqa: BLE001
        return False, f"signature sidecar {sig_path.name} is not " \
                      f"valid base64"
    if len(signature) != 64:
        return False, f"signature sidecar {sig_path.name} decodes " \
                      f"to {len(signature)} bytes, not the 64 of " \
                      f"an Ed25519 signature"
    if _ed25519_verify is None:
        return False, "the Ed25519 verifier (core/health/updater.py) " \
                      "could not be imported"
    if not _ed25519_verify(PINNED_UPDATE_PUBLIC_KEY,
                            manifest_bytes, signature):
        return False, "the signature does not verify against " \
                      "the pinned release public key " \
                      "(core/health/updater.py PINNED_UPDATE_PUBLIC_KEY)"
    return True, ""


# ------------------------------------------------------------------
# User store + trust-prompt seam (v5.47, programme item 15, (d2))
# ------------------------------------------------------------------

_trust_prompt_handler = None


def set_trust_prompt_handler(fn) -> None:
    """Register the human trust-prompt handler for user-added
    plugins (v5.47, programme item 15).

    fn(filename: str, sha256: str, capabilities: list | None)
    -> bool — return True only when the human explicitly agreed
    to trust this exact file content. Registering replaces any
    previous handler; pass None to unregister (headless mode:
    every unlisted plugin is then refused). Mirrors
    core/confirm_gate.py's register_handler contract."""
    global _trust_prompt_handler
    _trust_prompt_handler = fn


def clear_trust_prompt_handler() -> None:
    """Unregister the trust-prompt handler (refuse-everything
    returns for user-added plugins)."""
    set_trust_prompt_handler(None)


def has_trust_prompt_handler() -> bool:
    """True when a trust-prompt handler is currently registered."""
    return _trust_prompt_handler is not None


def _user_trust_store_path() -> Path:
    """Where user-approved plugin pins live: data/ — never the
    shipped manifest (rule (d2)). DATA_DIR is read fresh so
    suites can patch it to a fixture directory."""
    return DATA_DIR / USER_TRUST_STORE_NAME


def load_user_trusted_plugins() -> dict:
    """The user store: {filename: pinned sha256} the human has
    approved. {} when the store is missing or unreadable — an
    unreadable store simply means everything unlisted prompts
    (or refuses headless) again; it never grants anything."""
    try:
        data = json.loads(
            _user_trust_store_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items()}


def _pin_user_trusted_plugin(filename: str, sha256: str) -> bool:
    """Record one human approval in the user store. Returns True
    when the pin was written. A failed write is loud but not
    fatal to THIS load — the human did approve these exact
    bytes; the cost is only that the next load prompts again."""
    store = load_user_trusted_plugins()
    store[filename] = sha256
    try:
        store_base.save_json_store(
            _user_trust_store_path(), store, expect=dict,
            indent=2, sort_keys=True)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[Plugins] ERROR: could not pin {filename} into "
              f"the user trust store ({e}) — it will prompt "
              f"again on the next load.")
        return False


def _user_plugin_trusted(path: Path, actual: str,
                         capabilities) -> bool:
    """The user-store verdict for one UNLISTED plugin file
    (v5.47, programme item 15, rule (d2)): True only when its
    exact bytes are already pinned from an earlier approval, or
    the registered trust-prompt handler approves them now (and
    the approval is pinned). Every other outcome — no handler,
    a handler that says no, a handler that raises — is a loud
    refusal. Called ONLY for files the shipped manifest does
    not list; see the governing rule (d3) in the docstring."""
    pinned = load_user_trusted_plugins().get(path.name)
    if pinned is not None and pinned == actual:
        print(f"[Plugins] {path.name}: user-added plugin, hash "
              f"matches its user-store pin — loading without a "
              f"prompt.")
        return True
    if pinned is not None:
        print(f"[Plugins] {path.name}: user-added plugin whose "
              f"hash CHANGED since it was trusted (pin "
              f"{pinned[:12]}…, file {actual[:12]}…) — it must "
              f"be approved again.")
    handler = _trust_prompt_handler
    if handler is None:
        print(f"[Plugins] ERROR: refusing {path.name}: it is a "
              f"user-added plugin (not in the signed shipped "
              f"manifest) and no trust-prompt handler is "
              f"registered, so nobody can approve it (headless "
              f"run). Register one with "
              f"set_trust_prompt_handler() in "
              f"core/plugin_loader.py.")
        return False
    try:
        approved = bool(handler(path.name, actual, capabilities))
    except Exception:  # noqa: BLE001 — a broken prompt denies
        print(f"[Plugins] ERROR: refusing {path.name}: the "
              f"trust-prompt handler raised:")
        traceback.print_exc()
        return False
    if not approved:
        print(f"[Plugins] ERROR: refusing {path.name}: the user "
              f"did not approve this user-added plugin at the "
              f"trust prompt.")
        return False
    print(f"[Plugins] {path.name}: user approved this "
          f"user-added plugin at the trust prompt — pinning its "
          f"hash in the user store ({USER_TRUST_STORE_NAME}).")
    _pin_user_trusted_plugin(path.name, actual)
    return True


def regenerate_hash_manifest(plugins_dir: Path | None = None) -> dict:
    """(Re)build plugins/plugins_hashes.json for every loadable
    plugin file in the directory and return the manifest. This is
    the documented regeneration path after a deliberate plugin
    edit (see the module docstring).

    v5.47 (programme item 15): the regenerated manifest is
    UNSIGNED — under rule (d1) no shipped plugin will load from
    it until the release step signs it offline with
    packaging/sign_manifest.py --plugin-manifest. That is
    deliberate: the signing key never lives in this tree, so
    this tool must not be able to produce a loadable manifest
    on its own."""
    directory = plugins_dir or PLUGINS_DIR
    directory.mkdir(exist_ok=True)
    previous = load_hash_manifest(directory) or {}
    manifest = {}
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        if path.is_symlink():
            print(f"[Plugins] WARNING: {path.name} is a symlink "
                  f"and was left out of the hash manifest.")
            continue
        manifest[path.name] = _sha256_file(path)
    added = sorted(set(manifest) - set(previous))
    if added:
        print(f"[Plugins] WARNING: regenerating adds "
              f"{added} to the shipped manifest; signing it "
              f"would make them shipped plugins.")
    store_base.atomic_write(
        directory / HASH_MANIFEST_NAME,
        json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print(f"[Plugins] Hash manifest regenerated for "
          f"{len(manifest)} plugin(s): "
          f"{directory / HASH_MANIFEST_NAME}")
    print(f"[Plugins] NOTE (v5.47): the regenerated manifest is "
          f"UNSIGNED — shipped plugins will refuse to load until "
          f"it is signed offline (packaging/sign_manifest.py "
          f"--plugin-manifest).")
    return manifest


# ------------------------------------------------------------------
# Scan cache (GAPS-29, E-V2) — discover_plugins() used to re-scan
# and re-exec every plugin module on EVERY call (registry load,
# Skills page, galaxy first open, Learned plugin list: 3–4 full
# scans a session). The cache is keyed by the directory
# fingerprint + the caller's existing_names snapshot; see
# discover_plugins() for the contract.
# ------------------------------------------------------------------

_DISCOVER_CACHE: dict[tuple, list[dict[str, Any]]] = {}


def _discover_fingerprint(plugins_dir: Path | None = None) -> tuple:
    """What a cached scan was made from: every plugin file's
    sha256, the shipped manifest + its signature, and the user
    trust store. Any of those changing means the next call
    re-scans; a missing file hashes as None (a file that comes
    back is a change too). Reading + hashing ~10 small files is
    the whole cost of a cache hit — no exec_module."""
    directory = plugins_dir or PLUGINS_DIR
    parts: list = []
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        try:
            parts.append((path.name, _sha256_file(path)))
        except Exception:  # noqa: BLE001 — unreadable is a change
            parts.append((path.name, None))
    for name, path in (
            (HASH_MANIFEST_NAME, directory / HASH_MANIFEST_NAME),
            (HASH_MANIFEST_SIG_NAME, directory / HASH_MANIFEST_SIG_NAME),
            (USER_TRUST_STORE_NAME, _user_trust_store_path())):
        try:
            parts.append((name, _sha256_file(path)))
        except Exception:  # noqa: BLE001 — missing is a state
            parts.append((name, None))
    return tuple(parts)


def discover_plugins(existing_names=None, refresh=False) -> list[dict[str, Any]]:
    """Scans the plugins/ directory and loads all valid plugin modules.

    `existing_names` is the caller's snapshot of tool names that
    existed BEFORE plugin loading (built-ins): a plugin colliding
    with one — or with an earlier plugin in this scan — is skipped
    with a loud error (H19a). Every candidate is hash-verified
    against plugins/plugins_hashes.json before it is executed
    (H19c), and its capability declaration is attached as
    `_capabilities` / `_gate_class` for the registrar (H19b).

    v5.47 (programme item 15): before any of that, the shipped
    manifest's own Ed25519 signature is verified (rule (d1)), and
    a file the manifest does not list goes through the user
    store instead (rule (d2)), under the governing rule (d3):
    listed files answer to the shipped store only.

    GAPS-29 (E-V2): scans are CACHED. A full scan re-executes
    every plugin module, and four call sites used to pay that
    on every call (registry load at startup, the Skills page,
    the galaxy's first open, the Learned page's plugin list).
    The cache is keyed by the directory fingerprint (every
    plugin file's sha256 + the manifest + its signature +
    the user trust store) AND the caller's `existing_names`
    (the collision verdict depends on it, so two callers with
    different snapshots hold different entries). A repeat call
    with unchanged files and the same snapshot returns the
    cached list without re-executing anything. `refresh=True`
    (the Rescan button, tests) forces a fresh scan; a changed
    file, manifest, signature or trust pin changes the
    fingerprint, so the next call re-scans on its own."""
    try:
        PLUGINS_DIR.mkdir(exist_ok=True)
    except OSError:
        return []
    key = (str(PLUGINS_DIR), str(DATA_DIR),
           _discover_fingerprint(),
           frozenset(existing_names or ()),
           id(_trust_prompt_handler))
    if not refresh and key in _DISCOVER_CACHE:
        return [copy.deepcopy(entry)
                for entry in _DISCOVER_CACHE[key]]
    discovered = _discover_plugins_uncached(existing_names)
    _DISCOVER_CACHE.pop(key, None)
    _DISCOVER_CACHE[key] = [copy.deepcopy(entry)
                            for entry in discovered]
    while len(_DISCOVER_CACHE) > 8:
        _DISCOVER_CACHE.pop(next(iter(_DISCOVER_CACHE)))
    return [copy.deepcopy(entry) for entry in discovered]


def clear_plugin_cache() -> None:
    """Drop every cached plugin scan (GAPS-29, E-V2 — tests and
    the Rescan path; a changed file already invalidates the
    cache through the fingerprint, so this is for callers that
    need a fresh scan without touching the files)."""
    _DISCOVER_CACHE.clear()


def _discover_plugins_uncached(existing_names=None) -> list[dict[str, Any]]:
    """The full scan: hash/trust/collision checks, then
    exec_module per plugin. See discover_plugins() for the
    contract; this is the uncached half, called once per
    (fingerprint, snapshot) pair."""
    try:
        PLUGINS_DIR.mkdir(exist_ok=True)
    except OSError:
        return []
    discovered = []
    taken = {str(n).casefold() for n in (existing_names or ())}
    manifest = load_hash_manifest()
    if manifest is None:
        print(f"[Plugins] ERROR: hash manifest "
              f"{PLUGINS_DIR / HASH_MANIFEST_NAME} is missing or "
              f"unreadable — refusing to load ANY plugin. If the "
              f"plugins are deliberate, regenerate it: "
              f"regenerate_hash_manifest() in core/plugin_loader.py.")
        # v5.47 (programme item 15): with no manifest there is no
        # shipped list to govern by (rule (d3)), so the user store
        # does not get a say either — refuse everything, as before.
        shipped_sig_ok, shipped_sig_reason = False, "no manifest"
    else:
        # (d1) Authenticate the shipped manifest BEFORE trusting
        # any hash in it — once per scan, not once per file.
        shipped_sig_ok, shipped_sig_reason = \
            verify_shipped_manifest_signature()
        if not shipped_sig_ok:
            print(f"[Plugins] ERROR: the shipped plugin manifest "
                  f"{PLUGINS_DIR / HASH_MANIFEST_NAME} is NOT "
                  f"trusted: {shipped_sig_reason}. Every plugin "
                  f"it lists is REFUSED. (A release manifest is "
                  f"signed offline — packaging/sign_manifest.py "
                  f"--plugin-manifest.)")

    candidates = [path for path in sorted(PLUGINS_DIR.glob("*.py"))
                  if not path.name.startswith("_")]
    if len(candidates) > 200:
        print(f"[Plugins] ERROR: {len(candidates)} plugin files "
              f"found; only the first 200 are considered.")
        candidates = candidates[:200]
    for path in candidates:
        if path.is_symlink():
            print(f"[Plugins] ERROR: refusing {path.name}: "
                  f"plugin files must not be symlinks.")
            continue
        try:
            if path.stat().st_size > 1_000_000:
                print(f"[Plugins] ERROR: refusing {path.name}: "
                      f"plugin files are capped at 1 MB.")
                continue
        except OSError as e:
            print(f"[Plugins] ERROR: refusing {path.name}: "
                  f"could not stat it ({e}).")
            continue
        if manifest is None:
            print(f"[Plugins] ERROR: refusing {path.name}: no hash "
                  f"manifest to verify it against.")
            continue
        try:
            actual = _sha256_file(path)
        except Exception as e:  # noqa: BLE001
            print(f"[Plugins] ERROR: refusing {path.name}: could "
                  f"not hash it ({e}).")
            continue
        # The capability declaration is parsed before the trust
        # branch: reading a file's head is not executing it, and
        # the trust prompt (d2) must show the human what the
        # plugin declares it needs.
        try:
            raw_text = path.read_text(encoding="utf-8",
                                      errors="replace")
        except Exception as e:  # noqa: BLE001
            print(f"[Plugins] ERROR: refusing {path.name}: could "
                  f"not read it ({e}).")
            continue
        capabilities = parse_capabilities(raw_text)
        derived = derived_capabilities(raw_text)
        effective = sorted(set(capabilities or ()) | set(derived))
        # Gate C (P2-1) — MANIFEST + COLLISION BEFORE IMPORT.
        # The plugin's name is read from the file's AST above
        # and collision-checked HERE. Importing first and
        # checking after would already have executed the
        # plugin's top-level code — exactly what the old order
        # did for colliding or malformed plugins. A refusal
        # here means the file was NOT imported.
        static_meta, static_err = static_plugin_meta(raw_text)
        if static_meta is None:
            print(f"[Plugins] ERROR: refusing {path.name}: its "
                  f"PLUGIN manifest cannot be validated before "
                  f"import ({static_err}) — the file was NOT "
                  f"imported.")
            continue
        if static_meta["name"].casefold() in taken:
            print(f"[Plugins] ERROR: plugin "
                  f"'{static_meta['name']}' from {path.name} "
                  f"COLLIDES with an existing tool of the same "
                  f"name — SKIPPED WITHOUT IMPORTING, the "
                  f"existing tool was NOT overridden.")
            continue
        if path.name in manifest:
            # (d3) GOVERNING RULE: a listed file answers to the
            # shipped store ONLY — signature first, then hash.
            # The user store is never consulted for it, so a pin
            # cannot resurrect a shipped plugin whose manifest
            # was tampered with.
            if not shipped_sig_ok:
                print(f"[Plugins] ERROR: refusing {path.name}: "
                      f"it is a shipped plugin but the shipped "
                      f"manifest is not trusted "
                      f"({shipped_sig_reason}).")
                continue
            expected = manifest[path.name]
            if actual != expected:
                print(f"[Plugins] ERROR: refusing {path.name}: "
                      f"SHA-256 mismatch (manifest "
                      f"{str(expected)[:12]}…, file "
                      f"{actual[:12]}…) — the file changed since "
                      f"the manifest was made. If the change is "
                      f"deliberate, regenerate the manifest "
                      f"(regenerate_hash_manifest()) and re-sign "
                      f"it for release.")
                continue
        else:
            # (d2) Not listed in the shipped manifest: a
            # user-added plugin. It needs a user-store pin for
            # these exact bytes or a fresh trust-prompt approval.
            if not _user_plugin_trusted(path, actual, effective):
                continue
        try:
            # 10b ruling #21: namespaced module name. A plugin file
            # named e.g. json.py used to register as bare "json" in
            # sys.modules and clobber the stdlib module process-wide
            # (same for any app top-level name). "vyuk_plugin.<stem>"
            # can never collide with a stdlib/app name, and the
            # single plugins/ dir makes same-stem collisions
            # impossible (one file per stem), so no suffix is needed.
            module_name = f"vyuk_plugin.{path.stem}"
            spec = importlib.util.spec_from_file_location(
                module_name, path)
            mod = importlib.util.module_from_spec(spec)
            # Register before exec_module (the importlib recipe):
            # a module-level @dataclass with string annotations
            # (e.g. `from __future__ import annotations`) resolves
            # them through sys.modules[__name__].__dict__ — without
            # this the import dies with "'NoneType' object has no
            # attribute '__dict__'". Same one-line fix as
            # core/personal_skills.py (field-check fix #24).
            sys.modules[module_name] = mod
            outcome = {}

            source_bytes = path.read_bytes()

            def _exec_plugin():
                try:
                    code = compile(source_bytes, str(path), "exec")
                    exec(code, mod.__dict__)
                except BaseException as exc:
                    outcome["error"] = exc

            worker = threading.Thread(
                target=_exec_plugin, daemon=True,
                name=f"vyuk-plugin-import-{path.stem}")
            worker.start()
            worker.join(PLUGIN_IMPORT_TIMEOUT_S)
            if worker.is_alive():
                sys.modules.pop(module_name, None)
                print(f"[Plugins] ERROR: refusing {path.name}: "
                      f"import did not finish within "
                      f"{PLUGIN_IMPORT_TIMEOUT_S:g} seconds and "
                      f"was abandoned; discovery was not blocked.")
                continue
            if "error" in outcome:
                sys.modules.pop(module_name, None)
                print(f"[Plugins] Error loading {path.name}: "
                      f"{type(outcome['error']).__name__}: "
                      f"{outcome['error']}")
                continue

            plugin_meta = getattr(mod, "PLUGIN", None)
            plugin_run = getattr(mod, "run", None)

            if not isinstance(plugin_meta, dict) or not callable(plugin_run):
                sys.modules.pop(module_name, None)
                print(f"[Plugins] Skipping {path.name}: missing PLUGIN dict or run() function")
                continue
            if inspect.iscoroutinefunction(plugin_run):
                sys.modules.pop(module_name, None)
                print(f"[Plugins] ERROR: refusing {path.name}: "
                      f"run() is async; plugin handlers must be "
                      f"plain functions.")
                continue

            # Gate C (P2-1) — runtime/static consistency: the
            # executed PLUGIN name must be the statically
            # validated one. A plugin that rewrites its own
            # name after the literal (PLUGIN["name"] = ...) was
            # not the name that was collision-checked above.
            if plugin_meta.get("name") != static_meta["name"]:
                sys.modules.pop(module_name, None)
                print(f"[Plugins] ERROR: plugin from {path.name} "
                      f"declares a different name at runtime "
                      f"({plugin_meta.get('name')!r}) than its "
                      f"static manifest ({static_meta['name']!r}) "
                      f"— SKIPPED, the static check did not cover "
                      f"the runtime name.")
                continue

            # (a) COLLISION — loud, skip, never override.
            # Defense-in-depth: the pre-import check above
            # already refused collisions, so this can only fire
            # if the taken set changed mid-scan.
            name = plugin_meta.get("name")
            if str(name).casefold() in taken:
                sys.modules.pop(module_name, None)
                print(f"[Plugins] ERROR: plugin '{name}' from "
                      f"{path.name} COLLIDES with an existing tool "
                      f"of the same name — SKIPPED, the existing "
                      f"tool was NOT overridden.")
                continue

            plugin_meta["_handler"] = plugin_run
            plugin_meta["_source"] = str(path)
            plugin_meta["_capabilities"] = capabilities
            plugin_meta["_derived_capabilities"] = derived
            plugin_meta["_effective_capabilities"] = effective
            plugin_meta["_gate_class"] = effective_gate_class(
                capabilities, derived)
            undeclared = sorted(set(derived) - set(capabilities or ()))
            if undeclared:
                print(f"[Plugins] WARNING: {path.name} uses "
                      f"undeclared capabilities {undeclared}; its "
                      f"gate class was raised to "
                      f"{plugin_meta['_gate_class']}.")
            if capabilities is None:
                print(f"[Plugins] WARNING: {path.name} declares no "
                      f"capabilities (no '# vyuk-plugin:' line) — "
                      f"it will be gated like a state-changing tool "
                      f"(the conservative default).")
            taken.add(str(name).casefold())
            discovered.append(plugin_meta)
            print(f"[Plugins] Loaded: {plugin_meta.get('name', path.stem)} from {path.name}")

        except BaseException:  # noqa: BLE001
            sys.modules.pop(f"vyuk_plugin.{path.stem}", None)
            print(f"[Plugins] Error loading {path.name}:")
            traceback.print_exc()

    return discovered


def uninstall_user_plugin(filename) -> dict:
    if (not isinstance(filename, str)
            or Path(filename).name != filename
            or not filename.endswith(".py")
            or filename.startswith("_")):
        return {"ok": False, "filename": filename,
                "error": "Not a user plugin filename."}
    manifest = load_hash_manifest()
    if manifest is None:
        return {"ok": False, "filename": filename,
                "error": "The shipped plugin manifest is missing "
                         "or unreadable, so shipped and user "
                         "plugins cannot be told apart."}
    folded = filename.casefold()
    if any(str(name).casefold() == folded for name in manifest):
        return {"ok": False, "filename": filename,
                "error": "This is a shipped plugin; it cannot be "
                         "uninstalled through the user store."}
    actual_name = filename
    try:
        for entry in PLUGINS_DIR.iterdir():
            if entry.name.casefold() == folded:
                actual_name = entry.name
                break
    except OSError:
        pass
    path = PLUGINS_DIR / actual_name
    removed_file = False
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
            removed_file = True
        elif path.exists():
            return {"ok": False, "filename": filename,
                    "error": "The plugin path is not a file."}
    except OSError as exc:
        return {"ok": False, "filename": filename,
                "error": "Could not remove the plugin file. "
                + plain_error_text(exc)}
    removed_pycache = 0
    cache_dir = PLUGINS_DIR / "__pycache__"
    try:
        for cached in cache_dir.glob(
                Path(actual_name).stem + ".*.pyc"):
            cached.unlink()
            removed_pycache += 1
    except OSError:
        pass
    store = load_user_trusted_plugins()
    pin_keys = [name for name in store
                if str(name).casefold() == folded]
    pin_removed = bool(pin_keys)
    for name in pin_keys:
        store.pop(name, None)
    if pin_removed:
        try:
            store_base.save_json_store(
                _user_trust_store_path(), store, expect=dict,
                indent=2, sort_keys=True)
        except Exception as exc:
            return {"ok": False, "filename": filename,
                    "removed_file": removed_file,
                    "error": "The plugin file was removed but its "
                             "trust pin could not be cleaned. "
                             + plain_error_text(exc)}
    if not removed_file and not pin_removed:
        return {"ok": False, "filename": filename,
                "removed_file": False, "pin_removed": False,
                "error": "No such user plugin file or trust pin."}
    sys.modules.pop(f"vyuk_plugin.{Path(actual_name).stem}", None)
    clear_plugin_cache()
    return {"ok": True, "filename": actual_name,
            "removed_file": removed_file,
            "pin_removed": pin_removed,
            "removed_pycache": removed_pycache}


if __name__ == "__main__":  # documented regeneration path (H19c)
    regenerate_hash_manifest()
    sys.exit(0)
