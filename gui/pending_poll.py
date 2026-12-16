"""Shared poll-timer + worker-failure helpers (Tier 2, S-01/S-02).

The pending review queues (pending_approval / pending_question /
pending_reconcile / pending_recovery) and the journal reconcile /
compensate flows (journal_surface) all poll a worker thread with a
repeating QTimer parented to the window. Stopping the timer without
deleting it left one stopped timer per queue item / reconcile /
compensate accumulated as a child of the window; and the worker
bodies swallowed every exception, so a failed resolve / cancel /
reconcile gave the user no message at all (the refresh just showed
the old state again).

Both helpers live here so the fix is made once:

* :func:`stop_poll_timer` — stop + deleteLater() a poll timer.
  Never raises; safe to call on a stale wrapper.
* :func:`show_worker_failure` — surface a worker failure to the
  user: the failure is logged to stderr and shown in a non-modal
  HudDialog (``show()``, never ``exec()`` — a modal dialog in a
  poll tick would block the queue and the tests that drive it).
  Never raises; a display failure is silent, the refresh still
  runs. The dialog import is relative (``.design_system.dialogs``)
  — the one spelling that resolves identically under both the
  ``gui.*`` and ``voice_assistant.gui.*`` package identities.
"""


from __future__ import annotations
from .plain_error import plain_error_text


def stop_poll_timer(timer) -> None:
    """Stop a repeating poll QTimer and schedule its deletion.

    The timer is parented to the window, so a plain stop() leaves
    a stopped timer accumulated per queue item; deleteLater()
    returns it to Qt once the tick unwinds. Never raises.
    """
    try:
        timer.stop()
    except Exception:  # noqa: BLE001 — teardown never raises
        pass
    try:
        timer.deleteLater()
    except Exception:  # noqa: BLE001 — teardown never raises
        pass


def show_worker_failure(window, action, exc) -> None:
    """Surface a worker failure: log it and show it, never raise.

    ``action`` names the work that failed ("Review approval",
    "Reconcile journal entry", ...); ``exc`` is the exception the
    worker caught. The message goes to stderr (the app log) and
    to a non-modal HudDialog, so the user sees the failure
    instead of a silent no-op followed by an unchanged refresh.
    """
    try:
        import sys

        print(f"[vyuk] {action} failed: {exc}", file=sys.stderr)
    except Exception:  # noqa: BLE001 — logging never breaks the flow
        pass
    try:
        from .design_system.dialogs import HudDialog
    except Exception:  # noqa: BLE001 — no dialog without the module
        return
    try:
        dialog = HudDialog(
            window, title=f"{action} could not finish")
        dialog.add_title(f"{action} could not finish")
        dialog.add_body(
            f"{action} could not finish — nothing was changed. "
            "Try the Review again, or check the Doctor page.")
        dialog.add_details(plain_error_text(exc))
        dialog.add_buttons([("ok", "OK", "accept", True, False)])
        dialog.show()
    except Exception:  # noqa: BLE001 — display failure is silent;
        pass  # the refresh still runs.
