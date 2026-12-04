"""Bundled OAuth codes (commercial Phase 0, 2026-12-02).

"Continue with Google" was dead in every build run from source
— and in any release built the same way — because nothing ever
injected VYUK's own OAuth client codes: ``core/gemini_oauth.py``
returned ``_NO_CODES`` before a browser opened. The codes live
on the BUILD machine, never in the repo: the freeze step
(``installer/vyuk.spec``) reads ``GEMINI_OAUTH_CLIENT_ID`` /
``GEMINI_OAUTH_CLIENT_SECRET`` from the build machine's secret
store and writes them into ``vyuk_oauth_codes.json`` bundled
inside the frozen app (``_internal/``). This module is the
runtime read half of that: it finds and parses that file, and
nothing else.

Rules, all load-bearing:

* Source runs never read a bundled file — only a frozen build
  (``sys.frozen``) does. A stray JSON in the source tree must
  never silently become the sign-in identity.
* The values are NEVER logged, printed, or included in any
  error string. Callers get the pair; diagnostics get only
  "bundled" / "env" / "missing".
* A desktop OAuth client secret is extractable from any desktop
  binary by design — bundling it is the documented Google
  desktop-app model, not a leak. It is still stored protected
  when the user saves one (see ``SECRET_ENV_KEYS``); this file
  is the release build's copy, not a user secret store.
* The file is JSON with exactly ``client_id`` /
  ``client_secret``. Anything else in it is ignored; a
  malformed file reads as missing, never as a crash.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

BUNDLED_CODES_FILENAME = "vyuk_oauth_codes.json"


def _candidate_dirs(exe_dir: Path | None = None) -> list[Path]:
    """Where a frozen bundle keeps the codes file, in order."""
    dirs: list[Path] = []
    if exe_dir is not None:
        dirs.append(Path(exe_dir))
    try:
        exe = Path(sys.executable)
        dirs.append(exe.parent)
        dirs.append(exe.parent / "_internal")
    except Exception:  # noqa: BLE001 — no exe path, no candidates
        pass
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        dirs.append(Path(meipass))
        dirs.append(Path(meipass) / "_internal")
    seen: list[Path] = []
    for d in dirs:
        if d not in seen:
            seen.append(d)
    return seen


def bundled_oauth_codes(codes_file: str | Path | None = None,
                        frozen: bool | None = None) -> dict | None:
    """The bundled Gemini OAuth client codes, or None.

    ``codes_file`` is the test seam (an explicit path to read);
    production passes None and the frozen-bundle locations are
    searched. ``frozen`` overrides the ``sys.frozen`` check
    (tests only) — in production a source run always returns
    None, even if a file with that name happens to be lying
    around.
    """
    is_frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    # The frozen check applies to the test seam too: a source
    # run never reads a bundled file, even an explicitly named
    # one — the seam is for frozen-path tests, not a bypass.
    if not is_frozen:
        return None
    if codes_file is not None:
        candidates = [Path(codes_file)]
    else:
        candidates = [d / BUNDLED_CODES_FILENAME
                      for d in _candidate_dirs()]
    for path in candidates:
        try:
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — malformed = missing
            # A14: a malformed FIRST candidate must not abort the
            # search — a later candidate may hold a good file
            # (e.g. a stale copy beside the exe and a good one in
            # _internal). The old code returned None here, so one
            # bad file anywhere earlier in the search order killed
            # the whole lookup.
            continue
        if not isinstance(data, dict):
            continue
        client_id = str(data.get("client_id") or "").strip()
        client_secret = str(data.get("client_secret") or "").strip()
        if client_id and client_secret:
            return {"client_id": client_id,
                    "client_secret": client_secret}
        # A14: a dict without both keys is a malformed candidate,
        # not the end of the search — keep looking.
        continue
    return None


def oauth_codes_status() -> tuple[str, str]:
    """("bundled" | "env" | "missing", detail) — for doctor.py
    and the build check. The detail never contains a code value."""
    from .config import config

    env_id = (getattr(config, "gemini_oauth_client_id", "") or "").strip()
    env_secret = (
        getattr(config, "gemini_oauth_client_secret", "") or "").strip()
    if env_id and env_secret:
        return ("env", "Gemini sign-in codes are configured "
                       "(environment / .env).")
    if bundled_oauth_codes() is not None:
        return ("bundled", "Gemini sign-in codes are bundled with "
                           "this build (injected at freeze time).")
    return ("missing", "No Gemini sign-in codes: not in the "
                       "environment, not in .env, and not bundled "
                       "with this build — 'Continue with Google' "
                       "cannot work until a release build injects "
                       "them.")
