"""First-boot health gate — updates Phase 4 (U-07, D-UPD-04).

Runs on the first launch after an apply, right after
apply_staged() in main.py and before the main window
constructs. A failed boot restores the backup tree, discards
the staging, marks the version bad (never re-offered from the
same feed state) and opens the old version with a plain-words
notice. The swap path itself is untouched — the gate only runs
after a successful apply and only ever restores through the
existing _restore_from_backup().

What "the existing boot checks" means here (the plan's phrase,
corrected against the code — the code wins):

* gui/firstrun_g.run_boot_checks() (LINK / MIC / VOICE / MODE)
  FAILS on healthy installs — no microphone, no brain choice
  yet — so it can never gate a rollback; using it would roll
  back good updates on every fresh machine.
* core/health/integrity.verify_install_tree() is report-only,
  deferred until after first paint, and fails in a source
  checkout (unsigned manifest, developer-edited files); it is
  a detector, not a gate, and it stays that way.

So the gate is three checks that are actually about whether
the NEW tree can start, in order:

1. Version proof — the live core/version.py must parse and
   read exactly the applied version. A tree whose version file
   is missing or garbled after a verified swap is not the new
   build.
2. Syntax — every .py file in the applied inventory must
   compile. The canonical broken update (a syntax error that
   passes SHA-256 because the zip was built with it) is caught
   here, before any of it is imported.
3. Smoke import — `import core.version, core.health.updater`
   in a subprocess with the new tree on the path. The updater
   is Qt-free and stdlib-only, so a failure here means the new
   tree cannot even load its own update machinery, let alone
   open a window. Skipped on a frozen build: sys.executable
   there is the VYUK exe, not a Python interpreter, and
   running it with -c would launch a second VYUK instead of a
   smoke test (W-11's bundled interpreter is the path to
   re-enabling it there — recorded in the Phase 4 note).

Fail vs error (the fail-open rule): a check that FAILS (version
mismatch, syntax error, smoke-import exit != 0) rolls back. A
check that ERRORS (subprocess timeout, unreadable file, no
applied record to read the inventory from) lets the app open
anyway — the gate must never loop into repeated rollbacks over
a check it could not run, and a slow machine is not a broken
build. A restored old version can never re-apply the same bad
staging: the staging was already cleared by the successful
apply, the gate clears it again, the version is marked bad, and
apply_staged() itself refuses bad-marked staging (defence in
depth — see updater_apply).

Crash-marker, DEFERRED (updates Phase 5 decision, see
VYUK-updates-phase5-note.md): this gate does NOT cover a build
whose MainWindow construction crashes — the files compile and
the updater imports, so the gate passes and the window then
crashes on every launch. A crash-marker mechanism (record a
failed start, roll back after N consecutive failed starts)
was evaluated and deferred, not built: telling a crash from
a fast clean quit needs a clean-exit record that does not
exist (the app exits via sys.exit(app.exec()); no shutdown
record is written) plus a healthy signal from the window
path, which the full window cannot prove headless. Without
those two, N quick open-and-close runs after an update would
false-positive into rolling back a good build — a worse
failure than the manual reinstall the crash case needs
today. The design (version-scoped counter in data/, N=3,
rollback through the existing _restore_from_backup + notice)
is recorded in the Phase 5 note for a later phase, when the
clean-exit record and healthy signal exist to build on.

Nothing here raises across its public API: every outcome is a
state dict, because a gate failure must never stop VYUK from
starting.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from ..version import VERSION, canonical_version
from .updater_apply import _clear_staging, _restore_from_backup
from .updater_paths import (_APPLIED_NAME, _VERSION_REL, _backup_child, _confined_child, _data_dir,
                            _frozen_windows, _log,
                            _manual_install_message, _package_root,
                            _read_version_file)
from .updater_records import (is_version_bad, mark_version_bad,
                              read_and_clear_startup_notice,
                              record_rollback,
                              rollback_reason_sentence,
                              write_startup_notice)
from .updater_rollback import _read_applied

_SMOKE_TIMEOUT_S = 30


def _run_smoke_import(root: Path, *, timeout: float) -> dict:
    """Run the smoke import in a subprocess. Returns {"ok":
    True} or {"ok": False, "detail": ...} for a FAILED import,
    or {"ok": None, "detail": ...} when the check itself ERRORED
    (timeout / could not launch) — the caller treats None as
    fail-open. Never raises.

    The snippet imports core.version always, and
    core.health.updater only when the new tree actually
    contains it — a minimal tree (a test's fake root, or a
    future minimal build) has no updater module to import, and
    demanding it would fail every good update there."""
    if bool(getattr(sys, "frozen", False)):
        return {"ok": None,
                "detail": "smoke import skipped: a frozen build "
                          "has no Python interpreter to run it with"}
    parts = ["import core.version"]
    if (root / "core" / "health" / "updater.py").is_file():
        parts.append("import core.health.updater")
    snippet = "; ".join(parts)
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("PYTHON")}
    env["PYTHONPATH"] = str(root)
    env["PYTHONNOUSERSITE"] = "1"
    try:
        proc = subprocess.run(
            [sys.executable, "-s", "-c", snippet],
            cwd=str(root), env=env, timeout=timeout,
            capture_output=True, text=True)
    except subprocess.TimeoutExpired:
        return {"ok": None,
                "detail": f"smoke import timed out after {timeout}s"}
    except Exception as exc:  # noqa: BLE001 — launch failure
        return {"ok": None,
                "detail": f"smoke import could not run: {exc}"}
    if proc.returncode == 0:
        return {"ok": True}
    tail = (proc.stderr or proc.stdout or "").strip().splitlines()
    last = tail[-1].strip() if tail else "import failed"
    return {"ok": False,
            "detail": f"the new build could not be imported "
                      f"({last[:200]})"}


def _compile_inventory(root: Path, inventory: list[str]) -> dict:
    """Compile every .py file in the applied inventory. Returns
    {"ok": True} / {"ok": False, "detail": ...} (syntax error)
    / {"ok": None, "detail": ...} (a file could not be read —
    fail-open). Never raises."""
    checked = 0
    for rel in inventory:
        if not isinstance(rel, str) or \
                not rel.lower().endswith(".py"):
            continue
        if checked >= 5000:
            return {"ok": None,
                    "detail": "applied inventory is too large to "
                              "syntax-check in full at startup"}
        checked += 1
        path = _confined_child(root, rel)
        if path is None:
            return {"ok": None,
                    "detail": f"inventory path {rel!r} points "
                              f"outside the install tree"}
        try:
            if path.stat().st_size > 8 * 1024 * 1024:
                return {"ok": None,
                        "detail": f"{rel} is too large to "
                                  "syntax-check at startup"}
            source = path.read_bytes()
        except OSError as exc:
            return {"ok": None,
                    "detail": f"could not read {rel}: {exc}"}
        try:
            compile(source, rel, "exec")
        except SyntaxError as exc:
            return {"ok": False,
                    "detail": f"{rel} has a syntax error "
                              f"(line {exc.lineno}: "
                              f"{exc.msg})"}
    return {"ok": True}


def _restore_after_failed_boot(root: Path, applied: dict,
                               old_version: str | None,
                               new_version: str) -> dict:
    """Restore the backup tree after a failed first boot.
    Returns {"ok": True, "restored_to": ...} or {"ok": False,
    "detail": ...}. Never raises; the backup is kept on any
    failure so the restore can be retried or done by hand."""
    backup_dir = _backup_child(_data_dir(), applied.get("backup_dir"))
    if backup_dir is None:
        return {"ok": False,
                "detail": "the new version failed its first-boot "
                          "check and its backup is missing — "
                          "reinstall VYUK by hand to be safe"}
    inventory = applied.get("inventory")
    if not isinstance(inventory, list):
        inventory = []
    failures = _restore_from_backup(
        root, backup_dir, [r for r in inventory if isinstance(r, str)])
    if failures:
        _log(f"first-boot rollback of {new_version} was "
             f"incomplete: {failures}")
        return {"ok": False,
                "detail": "the new version failed its first-boot "
                          "check and its automatic rollback was "
                          "incomplete — reinstall VYUK by hand to "
                          "be safe"}
    live_version = _read_version_file(root / _VERSION_REL)
    expect = old_version or applied.get("from")
    if expect is not None and canonical_version(live_version) != \
            canonical_version(expect):
        _log(f"first-boot rollback of {new_version} restored "
             f"files but the version file reads {live_version!r}")
        return {"ok": False,
                "detail": "the new version failed its first-boot "
                          "check and the rollback restored files "
                          "but the version still reads differently "
                          "— reinstall VYUK by hand to be safe"}
    _clear_staging()
    shutil.rmtree(backup_dir, ignore_errors=True)
    try:
        (_data_dir() / _APPLIED_NAME).unlink(missing_ok=True)
    except OSError:
        pass
    return {"ok": True, "restored_to": live_version}


def run_first_boot_gate(applied: dict | None, *,
                        smoke_timeout: float = _SMOKE_TIMEOUT_S
                        ) -> dict:
    """The first-boot health gate. `applied` is the dict
    apply_staged() just returned; anything other than a fresh
    "applied" is not a first boot after an update and returns
    {"state": "not_applicable"}.

    Returns {"state": "ok"} when the new build passes,
    {"state": "rolled_back", ...} when it failed and the old
    build was restored (with "notice" — the plain-words line
    main.py shows — and "reason_code" "would_not_start"), or
    {"state": "error_fail_open", ...} when a check errored and
    the app must open anyway. Never raises."""
    if not isinstance(applied, dict) or \
            applied.get("state") != "applied":
        return {"state": "not_applicable"}
    if bool(getattr(sys, "frozen", False)):
        version = str(applied.get("to") or "") or None
        message = _manual_install_message(version) \
            if _frozen_windows() else (
                "This installed copy did not update in place, "
                "so there is no first-boot update proof or "
                "automatic rollback to report.")
        _log("first-boot gate not applicable on a frozen "
             "build; no version proof or rollback claimed")
        return {"state": "not_applicable",
                "manual_install": _frozen_windows(),
                "message": message}
    new_version = str(applied.get("to") or "")
    root = _package_root()
    record = _read_applied()
    # The backup's version file is the truth about what "old"
    # means here — the running process's VERSION constant is the
    # pre-apply build, and in a test harness the two can differ
    # (fake root at 6.2.0 under a 6.3.0 tree). Prefer the backup;
    # fall back to the applied record's "from".
    record_trusted = isinstance(record, dict) and \
        canonical_version(record.get("to")) == \
        canonical_version(new_version) and \
        canonical_version(record.get("from")) == \
        canonical_version(applied.get("from"))
    if isinstance(record, dict) and not record_trusted:
        _log("first-boot gate: applied record does not match "
             "the applied update - its inventory and backup "
             "are not trusted")
        record = None
    old_version = None
    if isinstance(record, dict):
        backup_dir = _backup_child(
            _data_dir(), record.get("backup_dir"))
        if backup_dir is not None:
            old_version = _read_version_file(
                backup_dir / _VERSION_REL)
    if old_version is None:
        old_version = applied.get("from") or VERSION
    fail_detail = None
    # 1) Version proof.
    live_version = _read_version_file(root / _VERSION_REL)
    if canonical_version(live_version) != \
            canonical_version(new_version):
        fail_detail = (f"the new build's version file reads "
                       f"{live_version!r}, not {new_version!r}")
    # 2) Syntax over the applied inventory (skipped, noted,
    #    when the applied record is missing — the record write
    #    is best-effort, so a missing record must not itself
    #    fail the gate).
    inventory = None
    if fail_detail is None:
        if isinstance(record, dict) and \
                isinstance(record.get("inventory"), list):
            inventory = [r for r in record["inventory"]
                         if isinstance(r, str)]
            compiled = _compile_inventory(root, inventory)
            if compiled["ok"] is False:
                fail_detail = compiled["detail"]
            elif compiled["ok"] is None:
                _log(f"first-boot gate for {new_version}: "
                     f"{compiled['detail']} — proceeding "
                     f"(fail-open)")
        else:
            _log(f"first-boot gate for {new_version}: no applied "
                 f"record inventory — syntax check skipped")
    # 3) Smoke import (skipped on frozen builds — see module
    #    docstring; a skip is neutral, never a failure).
    if fail_detail is None:
        try:
            smoke = _run_smoke_import(root, timeout=smoke_timeout)
        except Exception as exc:  # noqa: BLE001 — fail-open
            smoke = {"ok": None,
                     "detail": f"smoke import raised: {exc}"}
        if smoke["ok"] is False:
            fail_detail = smoke["detail"]
        elif smoke["ok"] is None:
            _log(f"first-boot gate for {new_version}: "
                 f"{smoke['detail']} — proceeding (fail-open)")
    if fail_detail is None:
        return {"state": "ok", "version": new_version,
                "from": old_version}
    # Failed boot: restore, mark bad, record the reason, stage
    # the notice. The version is marked bad even when the
    # restore itself fails — the build proved it cannot start,
    # so it must never be re-offered from the same feed state.
    _log(f"first-boot gate FAILED for {new_version}: "
         f"{fail_detail} — rolling back to {old_version}")
    sha256 = None
    if isinstance(record, dict):
        sha256 = record.get("sha256")
    mark_version_bad(new_version, sha256,
                     reason_code="would_not_start",
                     from_version=old_version)
    restored = _restore_after_failed_boot(root,
                                          record or applied,
                                          old_version, new_version)
    sentence = rollback_reason_sentence(
        "would_not_start", from_version=new_version,
        to_version=restored.get("restored_to") or old_version)
    if restored.get("ok"):
        record_rollback("would_not_start",
                        from_version=new_version,
                        to_version=restored.get("restored_to")
                        or old_version)
        notice = (sentence + " The update won't be offered "
                  "again — a newer version will be offered when "
                  "one is published.")
        write_startup_notice(notice)
        return {"state": "rolled_back", "version": new_version,
                "from": restored.get("restored_to") or old_version,
                "reason_code": "would_not_start",
                "reason": sentence, "notice": notice,
                "detail": fail_detail}
    notice = (f"VYUK {new_version} wouldn't start "
              f"({fail_detail}), and {restored['detail']}")
    write_startup_notice(notice)
    return {"state": "error", "version": new_version,
            "from": old_version, "reason_code": "would_not_start",
            "reason": sentence, "notice": notice,
            "detail": restored["detail"],
            "gate_detail": fail_detail}


__all__ = ["run_first_boot_gate", "read_and_clear_startup_notice",
           "is_version_bad"]
