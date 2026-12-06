"""Runtime just-in-time permission ask (installer Phase 3, slice C).

The wizard's camera / screen / files ask pages (``gui/onboarding_pages.
_page_ask``) never fire at runtime: they are wizard-page methods, and
no runtime call existed. This module is the runtime call the funnel
gate makes instead — one ask, once, at first use, per permission.

Verified first-use traces (fresh install, never decided, untainted
session — see the Phase 3 slice-C report for the full evidence):

* CAMERA — the gate fires. ``check_tool`` refuses (camera is
  fail-closed: ``core/permission_grants.FAIL_CLOSED_IDS``), so
  ``_exec_permission`` refuses with "has never been granted ...
  switch camera on in Settings" and no ask exists anywhere on the
  path. This module's ask is wired into that stage.
* SCREEN — the gate does NOT fire. Never-decided reads "unknown"
  and ``check_tool`` passes it (``permission_grants.check_tool``:
  only "denied" refuses); the plain look is Tier-0 observe by
  design ("looking is not acting") and runs with no ask at all,
  while the save path already has a per-session capture ask
  (``capture_guard.ensure_capture_allowed("screenshot_save")``).
  There is no funnel choke point to hang an ask on, and asking
  for a look would overturn the pinned Tier-0 design — so screen
  is NOT in ``JIT_ASK_PERMISSIONS``. Carried forward, not faked.
* FILES — the gate does NOT fire either ("unknown" passes, and
  folder scope passes unknown by Choice B); reads run with no ask
  at all, and the ask copy itself promises "she'll ask you each
  time instead" on skip, which contradicts the ask-once rule this
  slice was given. A files ask needs a folder picker at the gate
  plus a copy decision — also carried forward, not faked.

Shape (mirrors ``core/confirm_gate``'s registry, without its
batching / allowlist / taint machinery — a permission ask is not a
tool confirmation, so it must not inherit those semantics):

* The GUI registers one handler (``gui/window_services_trust``,
  next to the confirm handler). The handler shows the dialog on
  the GUI thread and returns "granted" | "denied" | None.
* ``request_answer`` runs the handler on a daemon thread and waits
  at most ``DEFAULT_TIMEOUT_S``; no handler, a timeout, a handler
  error, or an answer outside ("granted", "denied") all read as
  None — NO decision. A timeout is not a decline: nothing is
  recorded, so a later use asks again.
* ``apply_answer`` writes the decision through the Settings-only
  store path (``permission_grants.set_permission_state`` with
  ``via="settings"``, ``how="first-use ask"``) and re-reads: a
  change counts only when the re-read matches, like
  ``gui/pf_permissions.apply_permission_changes``.
* ``ask_once`` serialises concurrent first-use calls per
  permission, re-checks never-decided under the lock (a second
  caller whose ask was already answered never re-asks), and
  returns True exactly when the permission now reads granted.

A decline records a DURABLE denial — this is the established
first-use-ask pattern (the mic ask's "Not now" durably writes
``microphone: denied``, plan §1.6 row 3; the dialog states the
consequence, so the record is never a surprise). The second use
then refuses with the existing "switched off in Settings" wording
and its Settings pointer, and never re-asks. The way back is the
Settings switch, exactly as the refusal says.

This module is stdlib-only (``permission_grants`` is too), so the
funnel gate can consult it without import cycles.
"""

import logging
import threading

log = logging.getLogger("nova.permission_jit_ask")

DEFAULT_TIMEOUT_S = 60.0

# The budget a handler should self-limit against — the gate gives
# up at DEFAULT_TIMEOUT_S, so a handler that waits for a human
# must stop asking sooner and return its denial while the gate is
# still listening (the GUI handler's 55 s wait vs the gate's 60 s
# is this relationship, pinned here — same shape as
# confirm_gate.HANDLER_BUDGET_S).
HANDLER_BUDGET_S = DEFAULT_TIMEOUT_S - 5

# The permissions the funnel gate asks about at first use. CAMERA
# ONLY — see the module docstring for why screen/files are not
# here (no funnel choke point; pinned Tier-0-free design; files
# copy contradicts ask-once). The gate consults this set, so a
# later slice adds a permission here only with its own evidence.
JIT_ASK_PERMISSIONS = frozenset({"camera"})

#: The only answers a handler may return.
ANSWERS = ("granted", "denied")

_handler = None
_handler_lock = threading.Lock()

# Per-permission locks, so two concurrent first-use calls for one
# permission ask once between them (the second re-checks the store
# under the lock and returns the recorded outcome without asking).
_ask_locks: dict = {}
_ask_locks_lock = threading.Lock()


def register_handler(fn) -> None:
    """Register the human handler (GUI) for first-use asks."""
    global _handler
    with _handler_lock:
        _handler = fn


def clear_handler() -> None:
    """Drop the registered handler (tests / teardown)."""
    global _handler
    with _handler_lock:
        _handler = None


def has_handler() -> bool:
    """True when a human handler is registered."""
    with _handler_lock:
        return _handler is not None


def _ask_lock(permission_id: str) -> threading.Lock:
    with _ask_locks_lock:
        lock = _ask_locks.get(permission_id)
        if lock is None:
            lock = _ask_locks[permission_id] = threading.Lock()
        return lock


def request_answer(permission_id: str,
                   timeout_s: float = DEFAULT_TIMEOUT_S):
    """Ask the registered handler; None on anything but a clear answer.

    Returns "granted" | "denied", or None when there is no handler,
    the handler times out, raises, or answers outside the two
    values. None records NOTHING — a timeout is not a decline, so
    a later use asks again. Never raises.
    """
    pid = str(permission_id or "")
    if pid not in JIT_ASK_PERMISSIONS:
        return None
    with _handler_lock:
        handler = _handler
    if handler is None:
        return None
    try:
        timeout = float(timeout_s)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_S
    box: dict = {}

    def _run() -> None:
        try:
            box["answer"] = handler(pid)
        except Exception as exc:  # noqa: BLE001 — a broken handler denies
            box["error"] = exc

    thread = threading.Thread(target=_run, name="nova-jit-ask",
                              daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        log.warning("jit ask for %s timed out after %.1fs — "
                    "no decision recorded", pid, timeout)
        return None
    if "error" in box:
        log.warning("jit ask for %s failed (%s: %s) — no decision "
                    "recorded", pid, type(box["error"]).__name__,
                    box["error"])
        return None
    answer = box.get("answer")
    return answer if answer in ANSWERS else None


def apply_answer(permission_id: str, answer) -> bool:
    """Record one ask answer in the durable store.

    "granted" flips the permission on, "denied" flips it off, both
    through the Settings-only write path with how="first-use ask".
    Anything else writes nothing. Returns True when the answer was
    recorded as intended — the re-read matches the written state,
    like ``gui/pf_permissions.apply_permission_changes`` — and
    False on a failed write, a re-read mismatch, or an answer
    outside ("granted", "denied"). Never raises.
    """
    pid = str(permission_id or "")
    if pid not in JIT_ASK_PERMISSIONS or answer not in ANSWERS:
        return False
    try:
        from . import permission_grants as _pg

        state = "granted" if answer == "granted" else "denied"
        if not _pg.set_permission_state(pid, state, via="settings",
                                        how="first-use ask"):
            return False
        return _pg.get_state(pid) == state
    except Exception:  # noqa: BLE001 — a broken store denies
        return False


def ask_once(permission_id: str,
             timeout_s: float = DEFAULT_TIMEOUT_S) -> bool:
    """One first-use ask for `permission_id`; True iff granted.

    Asks only when the permission was never decided (a corrupt /
    unreadable store never asks — D2's no-ask-again trap, inherited
    from ``permission_never_decided``). A decision already recorded
    returns its outcome without asking, so concurrent first-use
    calls and repeat calls ask at most once. A timeout / missing
    handler / broken ask returns False and records nothing.
    Never raises.
    """
    pid = str(permission_id or "")
    if pid not in JIT_ASK_PERMISSIONS:
        return False
    with _ask_lock(pid):
        try:
            from . import permission_grants as _pg

            if not _pg.permission_never_decided(pid):
                return _pg.get_state(pid) == "granted"
        except Exception:  # noqa: BLE001 — an unreadable store denies
            return False
        answer = request_answer(pid, timeout_s=timeout_s)
        if answer is None:
            return False
        if not apply_answer(pid, answer):
            return False
        return answer == "granted"
