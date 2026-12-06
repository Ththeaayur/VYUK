# VYUK Updates — Phase 2 worker 1: the internal-cohort mechanism (U-17)

**Base:** branch `updates-phase01` @ `215a2e0`; work on `updates-phase02`.
**Status:** design + implementation + loopback tests, all green. Linux-only
verification; real-Windows field check still owed — nothing here claims it.

## The problem (Phase 0 §b, U-17)

Step 1 of the locked rollout sequence (D-UPD-02: internal → early →
25/50/100% general) was dead as written: `rollout_eligible()` had only
two paths to eligibility (opt-in cohort listed in the feed, or the
install-id hash bucket under `rollout_pct`), `set_cohort_opt_in()`
explicitly refused `internal`, and no owner registry, env var, or
build-time registration existed anywhere. A feed publishing
`cohorts: ["internal"]` offered the version to nobody, including the
owner.

## The chosen design: a local marker in data/, nothing in the feed

**The marker.** `data/update_internal.json`, containing exactly

```json
{"internal": true, "marked_at": "2026-12-06T17:00:00+00:00"}
```

Presence of the file with `"internal": true` is the whole signal. It
holds no identity — no install id, no account, no machine fingerprint
— just the boolean plus a `marked_at` timestamp for audit.

**The read path.** `is_internal_install()` in
`core/health/updater_policy.py` reads the marker (never raises; anything
unreadable, malformed, or saying otherwise means NOT internal — fail
closed). `check()` (`core/health/updater_check.py`) passes the result
as a new keyword argument, `is_internal=`, to `rollout_eligible()`;
when it is True and the feed names `"internal"` in its cohorts, the
install is offered the version even at `rollout_pct` 0, exactly like an
opted-in cohort beats the percentage. Revocation is still decided
first, so a pulled version is never offered — internal included.

**The write path.** `set_internal_install()` in `updater_policy.py`
is the only writer. Its only caller is the owner-only repo script
`scripts/mark_internal_install.py` — there is no voice tool, no
Settings handler, and no feed field that can call it. A test greps the
voice and GUI trees for any reference to the writer/reader/marker
filename and fails if one appears, so a future wiring must be
deliberate, not silent.

**Why not the obvious alternative — register the owner's install id
at build time?** The owner's install id is created at runtime on the
owner's machine (`install_id()` generates it on first run and stores
it in `data/`). Registering it at build time would mean publishing
the id — in the feed, in the repo, or in the release — and any
published allowlist of install ids is copyable by anyone who reads
the public feed, which is exactly requirement (b)'s forbidden shape.
The local-marker shape avoids the trap entirely: there is no id to
publish, because eligibility never depends on *which* install this
is, only on a fact that exists on the owner's disk and nowhere else.

## Why it is not spoofable via the feed

- The feed's only role is to *name* the group (`cohorts:
  ["internal"]`). Naming a group cannot place an install in it:
  `rollout_eligible()` takes `is_internal` as a caller-supplied
  boolean, and `check()` supplies it only from the local marker.
  There is no manifest field the feed could set to change it — the
  tests publish a feed carrying `internal: true`,
  `grant_internal: true`, `internal_installs: [<this install's real
  id>]`, and `owner_install_id: <same>` and the install is still
  `not_offered`.
- The marker is never read from the network, never written from the
  network, and the updater's signature verification is untouched:
  a tampered feed still fails exactly as before.
- `opted_in_cohorts()` now never returns `"internal"`, even if
  `update_cohorts.json` is hand-edited to list it — the opt-in file
  and the marker are separate paths on purpose, so a mistake in one
  cannot silently grant the other. `set_cohort_opt_in("internal",
  True)` still refuses, as before.

## Why it satisfies each requirement

- **(a) Survives updates.** The marker lives in `data/`, and the
  apply step never touches `data/`: `updater_apply.py` skips `data/`
  on backup and on restore (lines ~60–61, ~72–73, verified by read).
  The marker is not in the package tree the updater swaps, so a
  staged update cannot remove it and a rollback cannot restore over
  it.
- **(b) Not spoofable via the feed.** See above; proven by the
  feed-grant negative tests, not just by reasoning.
- **(c) Never identifies the user.** The marker contains no install
  id, no account, no machine fingerprint. It cannot be used to tell
  *whose* install it is — only that this disk is marked internal.
  (The install id still exists for the hash-bucket path, unchanged,
  and is never written into the marker.)
- **(d) Settable only by an explicit owner action on the owner's
  own machine.** The only writer is a repo script that is not a
  voice command, not a Settings toggle, and not shipped in the
  frozen app — the installer spec's `datas` list
  (`installer/vyuk.spec`) has no `scripts/` entry, so an installed
  VYUK contains no copy of it. The owner runs it by hand from their
  checkout. Exact command (source checkout, marks this repo's
  `data/`):

  ```console
  python scripts/mark_internal_install.py
  ```

  For an installed (frozen) VYUK, point at its data dir:

  ```console
  python scripts/mark_internal_install.py --data-dir "C:\Program Files\VYUK\data"
  ```

  with whatever Python the owner has on that machine (their dev
  Python, or the interpreter bundled with the installer once its
  path is settled — W-11 follow-on). Unmark with `--remove`.
- **(e) Testable on loopback.** All of it is proven below against a
  signed loopback feed with a fake app root behind the
  `NOVA_APP_ROOT` seam.

## Limits, stated plainly

- **This protects against the feed, not against someone who holds
  the machine.** Anyone who can write to `data/` can create the
  marker by hand — exactly as they could replace the app, read its
  `.env`, or copy its Google token. That is the same trust boundary
  as the machine itself. No local marker can do better without a
  secret on the machine, which would be the same problem one step
  removed (whoever can read the secret can forge the marker). The
  honest claim is: a remote attacker who can only publish or tamper
  with the public feed cannot grant themselves `internal`; a local
  attacker with write access was already inside the trust boundary.
- **The marker is not authenticated.** It is a plain JSON file, not
  a signature. Signing it would need the owner's private key on the
  machine at marking time and a verify step at check time; that
  buys nothing against the local-write threat above (the key would
  have to live on the same machine to mark it) and adds a failure
  mode (lost key = owner locked out of their own first rollout
  step). Deliberately not built.
- **The script's "owner-only" property is by distribution, not by
  cryptography.** It is owner-only because it is not shipped, not
  wired to any UI, and not reachable from the feed — not because it
  checks who runs it. If the script file ever ships in the frozen
  app (spec change), that property breaks; the
  `NoVoiceOrSettingsPathTests` test guards the voice/GUI half, but
  nothing in the suite guards the spec's datas list — a spec change
  adding `scripts/` should be reviewed with this note in hand.
- **Marking the wrong machine marks the wrong machine.** The script
  takes `--data-dir` on trust. Running it against a beta user's
  data dir (e.g. while helping them debug) would silently promote
  their install to internal. The confirmation line prints the full
  marker path so the owner can see what was marked; there is no
  undo beyond `--remove`.

## What changed (files)

- `core/health/updater_policy.py` — `is_internal_install()`,
  `set_internal_install()`, `rollout_eligible(..., is_internal=
  False)` internal path, `opted_in_cohorts()` never returns
  `"internal"`.
- `core/health/updater_check.py` — one line: passes
  `is_internal=is_internal_install()` into `rollout_eligible()`.
  Signature verification, staging, and apply paths untouched.
- `scripts/mark_internal_install.py` — new owner-only script
  (mark / `--remove`, `--data-dir` override).
- `tests/test_updates_phase2_internal.py` — new, 14 tests (below).
- `VYUK-updates-phase2-internal-note.md` — this note, in-repo copy.

## Tests

New file `tests/test_updates_phase2_internal.py` — **14 passed, 0
failed** (`/tmp/qtvenv/bin/python -m pytest
tests/test_updates_phase2_internal.py -v`, 13.7 s; engine-only, no
Qt, nothing skipped):

- Marker round-trip + unmark; marker holds no identity fields.
- Malformed marker (`not json`, `{"internal": false}`,
  `{"internal": "yes"}`) is not internal.
- `set_cohort_opt_in("internal", True)` still refuses.
- Hand-edited `update_cohorts.json` listing `"internal"` never
  surfaces it from `opted_in_cohorts()`.
- `rollout_eligible`: internal + `cohorts: ["internal"]` at 0% →
  eligible, cohort `"internal"`; non-internal → not offered;
  internal + `cohorts: ["early"]` at 0% → not offered.
- Feed grant attempt (extra fields `internal` /
  `grant_internal` / `internal_installs` / `owner_install_id`
  naming the real install id) changes nothing — policy level and
  full `check()` level against the signed loopback feed.
- Revoked beats internal (policy level and `check()` level).
- `check()` over the loopback feed: internal-marked install →
  `"available"`, cohort `"internal"`; unmarked → `"not_offered"`;
  internal + current version → `"up_to_date"`.
- No voice/GUI reference to the marker writer/reader/filename
  (source grep test over `core/wave*_voice_tools.py`,
  `core/update_voice_tools.py`, `gui/`).
- Owner script as a subprocess: `--data-dir` marks, `--remove`
  unmarks, exit 0.

Regressions, same venv — **124 passed, 0 failed**:

```console
/tmp/qtvenv/bin/python -m pytest tests/test_phase18_update.py \
  tests/test_mac_phase7_updater.py tests/test_updates_phase1_gui.py \
  tests/test_phase19_rollout_privacy.py tests/test_wave4e_voice.py -q
```

## Corrections to the plan

None. The plan's Phase 2 §5 entry for U-17 suggested "owner install
id registered at build time on the release machine — never by user
identity" as an example shape; the code wins over that example: a
build-time-registered install id cannot work without publishing the
id (see "Why not the obvious alternative" above), so the mechanism
built is the local marker instead. The plan's requirement — a
mechanism that exists and is not spoofable via the feed — is met by
the marker; the example route is not.

## Still owed / not verified here

- **Real-Windows field check (V-U-*):** the marker must be set on
  the owner's real Windows install (`--data-dir` against the
  installed data dir) and a `cohorts: ["internal"]` feed must offer
  the version there, with the 7-day Testing refresh-token expiry
  kept in mind for the beta window. Linux-only here.
- **First stepped rollout:** Phase 5's signed manifest publish must
  actually use `cohorts: ["internal"]` first; until then the
  mechanism is proven only on loopback.
- **Bundled-interpreter path for the script:** the exact path of
  the W-11 bundled Python inside the installed app is not settled,
  so the installed-app command above names no interpreter path —
  the owner uses their dev Python until that lands.
- **Spec-datas guard:** no test fails if a future spec change
  bundles `scripts/` into the frozen app (see Limits). Worth a
  one-line drift check when the installer track next touches the
  spec.
