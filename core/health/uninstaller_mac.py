"""Mac uninstaller — drag-to-Trash plus an explicit delete-my-data
choice, mirroring PF-24 (installer/vyuk.iss).

The Windows rule (PF-24): the uninstaller ASKS on a custom page
and deletes data/ only on the explicit delete-my-data choice; the
default is KEEP, and a missing choice page means no explicit
choice was ever made — data is never deleted without one. The Mac
shape of the same rule:

* Drag-to-Trash is the primary uninstall: the user drags
  VYUK.app to the Trash (or uses Finder). That removes the app
  and nothing else — the data dir is never inside the bundle,
  so it survives by construction.
* The in-app path is a Settings action ("Uninstall VYUK…", on
  the About card, darwin only) backed by
  :func:`request_uninstall` here: it shows the choice with the
  delete-my-data checkbox DEFAULT UNCHECKED, then — after the
  app quits — moves the .app to the Trash via Finder
  (``osascript``), never ``rm -rf`` on the running bundle, and
  deletes ``~/Library/Application Support/VYUK/`` ONLY when the
  box was explicitly checked.
* The Terminal path is ``installer/uninstall-vyuk-mac.sh``: the
  same two steps, the same default (keep data unless
  ``--delete-data``).

Safety rules, enforced in :func:`plan_uninstall` (pure, so the
suite can prove them without moving anything):

* The bundle must exist, be a directory, and end in ``.app``.
* The data dir is deleted ONLY when it resolves to exactly
  ``~/Library/Application Support/VYUK`` — any other path
  (``/``, ``~``, a typo, a symlink pointing elsewhere) is
  refused outright. ``rm -rf`` never runs on an unvalidated
  path.
* Reinstalling over an old .app keeps the data dir: neither
  the updater nor the installer ever touches it except on the
  explicit delete-my-data choice (asserted in
  tests/test_mac_phase7_updater.py).
* Uninstall also removes the per-user registrations the app
  created, best-effort and only the exact known files: the
  launchd autostart plist (``~/Library/LaunchAgents/
  com.vyuk.plist``, Phase 6), the browser-host manifests
  (``com.vyuk.browser_host.json`` under each browser's
  NativeMessagingHosts dir, Phase 5), and the launcher config
  (``~/Library/Application Support/VYUK/browser_host.json``).
  The browser extension itself is the user's (it lives in
  their browser profile) and is left alone — removing it
  would delete something the user may want to keep, and the
  extension without a host simply reports "host not
  registered".

UNVERIFIED: the Finder-trash move, the post-quit timing, and
the shell script have never run on a real Mac (no Mac is
available). The plan/request logic is Linux-tested with a fake
runner; the osascript itself is UNVERIFIED until Phase 8.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

from ..browser.install_register import (
    _DARWIN_CONFIG_DIR,
    _DARWIN_CONFIG_NAME,
    _DARWIN_MANIFEST_DIRS,
    HOST_NAME,
)
from ..presence import _DARWIN_LAUNCH_AGENTS, _DARWIN_PLIST_NAME

# The one data dir an uninstall may ever delete, relative to home.
_VYUK_DATA_REL = ("Library", "Application Support", "VYUK")


def _home_dir(home=None) -> Path:
    return Path(home) if home is not None else Path.home()


def _vyuk_data_dir(home=None) -> Path:
    """~/Library/Application Support/VYUK (`home` is a test seam)."""
    return _home_dir(home).joinpath(*_VYUK_DATA_REL)


def _is_safe_data_dir(path: Path, home=None) -> bool:
    """True only when `path` resolves to exactly the VYUK data
    dir under the given home: ``home/Library/Application
    Support/VYUK``, no more, no less. A symlinked parent that
    escapes elsewhere (e.g. "Application Support" pointing at
    /etc) resolves outside home and fails; ``/`` or ``~`` itself
    can never match (wrong depth and wrong leaf names). Never
    raises."""
    try:
        resolved = Path(path).resolve()
        home_resolved = _home_dir(home).resolve()
        rel = resolved.relative_to(home_resolved)
    except Exception:  # noqa: BLE001 — unresolvable/outside = unsafe
        return False
    return rel.parts == _VYUK_DATA_REL


def _current_bundle(bundle=None) -> Path | None:
    """The installed .app to uninstall: an explicit `bundle`
    (the test seam), else the running bundle derived from
    ``sys.executable`` when frozen (same rule as
    updater_mac._current_bundle). None when it cannot be
    established. Never raises."""
    try:
        if bundle is not None:
            candidate = Path(bundle)
            if candidate.is_dir() and candidate.suffix == ".app":
                return candidate.resolve()
            return None
        if not getattr(sys, "frozen", False):
            return None
        exe = Path(sys.executable).resolve()
        candidate = exe.parent.parent.parent
        if candidate.suffix != ".app":
            return None
        if not (candidate / "Contents" / "Info.plist").is_file():
            return None
        return candidate
    except Exception:  # noqa: BLE001 — an unresolvable bundle is None
        return None


def _registration_leftovers(home=None) -> list[Path]:
    """The exact per-user registration files uninstall removes
    (best-effort, only these paths): the launchd plist, the
    browser-host manifests, and the launcher config. Never
    raises."""
    base = _home_dir(home)
    leftovers = [base.joinpath(*_DARWIN_LAUNCH_AGENTS,
                               _DARWIN_PLIST_NAME)]
    app_support = base.joinpath("Library", "Application Support")
    for parts in _DARWIN_MANIFEST_DIRS.values():
        leftovers.append(
            app_support.joinpath(*parts, f"{HOST_NAME}.json"))
    leftovers.append(app_support.joinpath(*_DARWIN_CONFIG_DIR,
                                          _DARWIN_CONFIG_NAME))
    return leftovers


def plan_uninstall(bundle=None, home=None,
                   delete_data: bool = False) -> dict:
    """The uninstall plan, pure (nothing is moved or deleted).
    Returns {"ok": bool, "bundle": str | None, "data_dir": str,
    "delete_data": bool, "steps": [plain-words str, ...],
    "trash_target": str | None, "delete_target": str | None,
    "remove_files": [str, ...], "error": str | None}.

    ``delete_data`` defaults to False (PF-24: keep). A plan with
    "ok" False refuses the uninstall — the caller must not act
    on it. Never raises."""
    try:
        app = _current_bundle(bundle)
        if app is None:
            return {"ok": False, "bundle": None,
                    "data_dir": str(_vyuk_data_dir(home)),
                    "delete_data": bool(delete_data), "steps": [],
                    "trash_target": None, "delete_target": None,
                    "remove_files": [],
                    "error": "no VYUK.app bundle could be found to "
                             "uninstall"}
        data_dir = _vyuk_data_dir(home)
        delete_target = None
        if delete_data:
            if not _is_safe_data_dir(data_dir, home):
                return {"ok": False, "bundle": str(app),
                        "data_dir": str(data_dir),
                        "delete_data": True, "steps": [],
                        "trash_target": None, "delete_target": None,
                        "remove_files": [],
                        "error": "refusing to delete data: the VYUK "
                                 "data folder is not where it should "
                                 "be — nothing was deleted"}
            delete_target = str(data_dir)
        steps = [f"Move {app} to the Trash (via Finder)."]
        if delete_target is not None:
            steps.append(f"Delete {delete_target} (history, "
                         f"settings, voices, logs).")
        else:
            steps.append(f"Keep {data_dir} — a later reinstall "
                         f"finds your history, settings and voices "
                         f"where you left them.")
        steps.append("Remove the auto-start entry and the browser "
                     "host registration.")
        return {"ok": True, "bundle": str(app),
                "data_dir": str(data_dir),
                "delete_data": bool(delete_data), "steps": steps,
                "trash_target": str(app),
                "delete_target": delete_target,
                "remove_files": [str(p)
                                 for p in _registration_leftovers(home)],
                "error": None}
    except Exception as exc:  # noqa: BLE001 — a plan failure is a refusal
        return {"ok": False, "bundle": None,
                "data_dir": str(_vyuk_data_dir(home)),
                "delete_data": bool(delete_data), "steps": [],
                "trash_target": None, "delete_target": None,
                "remove_files": [],
                "error": f"couldn't plan the uninstall: {exc}"}


def _uninstall_shell(plan: dict, delay_s: int = 2) -> str:
    """The detached shell script that performs a planned
    uninstall AFTER the app quits (the caller quits once this
    returns "uninstall_requested"). The bundle is moved to the
    Trash via Finder — never ``rm -rf`` on the bundle. The data
    dir is removed only when the plan carries an explicit
    delete target (validated by plan_uninstall). Registration
    leftovers are removed best-effort (``rm -f``, exact paths
    only)."""
    trash = ("tell application \"Finder\" to move POSIX file "
             f"{shlex.quote(plan['trash_target'])} to trash")
    lines = [
        f"sleep {int(delay_s)}",
        f"osascript -e {shlex.quote(trash)}",
    ]
    if plan.get("delete_target"):
        lines.append(f"rm -rf -- {shlex.quote(plan['delete_target'])}")
    for path in plan.get("remove_files") or []:
        lines.append(f"rm -f -- {shlex.quote(path)}")
    return "; ".join(lines)


def request_uninstall(delete_data: bool = False, bundle=None,
                      home=None, runner=None,
                      delay_s: int = 2) -> dict:
    """Requests an uninstall: validates the plan, then spawns
    the detached post-quit shell (Finder trash + optional data
    delete) and returns {"state": "uninstall_requested",
    "delete_data": bool, "detail": ...}. The CALLER must quit
    the app immediately after this returns — the shell waits
    `delay_s` seconds for the quit before moving the bundle.
    `runner` is the test seam (a callable taking the argv list);
    without one the real detached Popen runs, darwin only.
    Never raises."""
    try:
        plan = plan_uninstall(bundle=bundle, home=home,
                              delete_data=delete_data)
        if not plan.get("ok"):
            return {"state": "error",
                    "message": plan.get("error")
                    or "the uninstall could not be planned"}
        shell = _uninstall_shell(plan, delay_s=delay_s)
        argv = ["sh", "-c", shell]
        if runner is not None:
            done = runner(argv)
            if getattr(done, "returncode", 1) != 0:
                return {"state": "error",
                        "message": "the uninstall helper could not "
                                   "be started — VYUK was not removed"}
        else:
            if sys.platform != "darwin":
                return {"state": "error",
                        "message": "uninstalling this way is a macOS "
                                   "feature — this machine isn't "
                                   "running macOS"}
            subprocess.Popen(argv, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             start_new_session=True)
        detail = ("VYUK is being moved to the Trash — the app "
                  "will quit now.")
        if plan.get("delete_target"):
            detail += (" Your VYUK data is being deleted too, as "
                       "you chose.")
        else:
            detail += (" Your VYUK data is kept, so a later "
                       "reinstall finds it where you left it.")
        return {"state": "uninstall_requested",
                "delete_data": bool(delete_data), "detail": detail}
    except Exception as exc:  # noqa: BLE001 — an uninstall request
        return {"state": "error",  # must never break Settings
                "message": f"couldn't request the uninstall: {exc}"}
