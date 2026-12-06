#!/usr/bin/env python3
"""Mark (or unmark) THIS machine's VYUK install as the owner's
internal install — updates Phase 2 (U-17).

    python scripts/mark_internal_install.py [--data-dir PATH] [--remove]

What it does: writes (or deletes) data/update_internal.json, the
local marker core/health/updater_policy.is_internal_install()
reads. A marked install is offered feed versions whose cohorts list
["internal"] — step 1 of the stepped rollout (D-UPD-02) — even at
rollout_pct 0. Nothing else changes: revocation still beats
internal, and the marker grants nothing on its own.

Run this ONLY on the owner's own machine, from the owner's own
checkout, by hand. It is deliberately NOT a voice command, NOT a
Settings toggle, and NOT shipped in the frozen app (the installer
spec has no scripts/ datas entry) — there is no in-app path that
can set the marker, and no feed field can set it either.

The marker holds no identity: no install id, no account, no
machine fingerprint — just {"internal": true, "marked_at": ...}.
It lives in data/, which the updater never touches on apply, so
it survives updates.

For an installed (frozen) VYUK, point at its data dir explicitly:

    python scripts/mark_internal_install.py --data-dir "C:\\Program Files\\VYUK\\data"

with whatever Python the owner has on that machine (their dev
Python, or the interpreter bundled with the installer once its
path is settled — W-11 follow-on). For a source checkout the
default (this repo's data/) is right.

Honest limit: this protects against the FEED granting internal to
the wrong install, not against someone who already holds the
machine — anyone who can write to data/ can create the marker by
hand, exactly as they could replace the app or read its .env.
That is the same trust boundary as the machine itself, and no
local marker can do better without a secret on the machine, which
would be the same problem one step removed. See
VYUK-updates-phase2-internal-note.md.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _resolve_data_dir(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    override = os.environ.get("NOVA_APP_ROOT", "").strip()
    if override:
        return Path(override).resolve() / "data"
    return REPO_ROOT / "data"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mark this machine's VYUK install as the "
                    "owner's internal install (updates U-17).")
    parser.add_argument(
        "--data-dir",
        help="VYUK data dir to mark (default: this repo's data/, "
             "or $NOVA_APP_ROOT/data when set).")
    parser.add_argument(
        "--remove", action="store_true",
        help="Remove the internal marker instead of creating it.")
    args = parser.parse_args(argv)

    from core.health.updater_policy import set_internal_install

    data_dir = _resolve_data_dir(args.data_dir)
    result = set_internal_install(not args.remove,
                                  data_dir=data_dir)
    if not result.get("ok"):
        print(f"could not {'remove' if args.remove else 'write'} "
              f"the internal marker in {data_dir}: "
              f"{result.get('reason')}", file=sys.stderr)
        return 1
    if args.remove:
        print(f"internal marker removed from {data_dir} — this "
              "install is no longer offered internal-cohort "
              "updates.")
    else:
        print(f"this install is now the internal install "
              f"(marker: {data_dir / 'update_internal.json'}). "
              "It will be offered feed versions with cohorts "
              "[\"internal\"].")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
