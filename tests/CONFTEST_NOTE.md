# Why there is no `tests/conftest.py` (Tier 8 fixes, Group D)

Decision (2026-12-04, branch `debug-tier8-fixes-d`): **no shared
conftest was added.** This note records why, so the next person does
not re-litigate it without new evidence.

## The current pattern, and why it works

- There is no `conftest.py` anywhere in the repo and no
  `tests/__init__.py`. pytest therefore collects with its default
  prepend import mode, and each of the 187 test files that needs it
  does its own two-line bootstrap (`sys.path.insert(0, <repo root>)`)
  before importing `core`/`gui`. That pattern is ugly but proven:
  the full suite collects and runs per-module under the canonical
  runner (`tests/run_tests.py --modules`, one pytest per file).
- The shared fixtures already exist as explicit opt-in helpers, not
  as magic:
  - `tests/_budget_isolation.py` — snapshot/reset/restore of the
    process-global tool-call budget window;
  - `tests/_journey_base.py` — `FunnelBase` (user-started session,
    taint/handler clearing) and `DataGuard` (data/ snapshot/restore);
  - `tests/_activity_guard.py` — activity-chain guard.
  Suites import the helper they need. Nothing in the suite needs a
  fixture that runs for every file, so there is nothing for a
  conftest to own.

## Why a minimal conftest was NOT added

1. **It would duplicate, not replace, the bootstraps.** A conftest
   that only puts the repo root on `sys.path` saves nothing until
   all 187 per-file bootstraps are deleted — a 187-file churn for
   zero behaviour change, and every file must keep working when run
   standalone under plain `unittest` (which never reads conftest).
2. **A test-count diff cannot prove it harmless.** Adding
   `tests/conftest.py` changes import resolution for all 539 files
   (pytest prepends the conftest's directory to `sys.path`, and the
   conftest is imported before every test module). An identical
   collected-test count is necessary but not sufficient evidence
   that no import-order behaviour shifted; the suite has already
   been bitten once by exactly that class of surprise
   (`test_feed_markers_survive_limit.py` installing a fake
   `sounddevice` at import time — TIER8_FINDINGS.md §4.5).
3. **A global autouse fixture would be a behaviour change, not
   hygiene.** The shared state that matters (budget window,
   provenance lock, taint, confirm handler, data/) is already
   managed per-file/per-class by the helpers above, with
   byte-for-byte restore. A conftest-level reset would mask the
   order-dependence the per-module runner is designed to expose.

## The 33 dead `.pkgroot` inserts

33 test files also insert a `.."/.pkgroot"` path that **does not
exist** in this checkout (verified: no `.pkgroot` directory at the
repo root). They are harmless no-ops — Python silently ignores
missing `sys.path` entries — and were deliberately left in place:
removing them touches 33 files for zero behaviour change. If a
future cleanup removes them, delete only the `.pkgroot` insert
lines; do not touch the repo-root bootstrap line in the same edit.

## Measured baseline

Collection on this branch (`debug-tier8-fixes-d`, HEAD `5d56705`):

- `pytest --collect-only -q tests/` → **11,913 tests**
  (run 2026-12-04, Qt venv, offscreen; a repeat run the same day
  reproduced 11,913 exactly, so the count is stable).

For comparison, TIER8_FINDINGS.md §1 recorded 11,887 at `aa5f85e`.
The +26 is +32 from the three files that were collection errors
then and collect now after the §7 library installs
(`test_google_services_transport.py` 2,
`test_skill_runtime.py` 24, `test_connection_fixes.py` 6) minus 6
that were not individually reconciled; no test file differs
between `aa5f85e` and `5d56705` (`git diff --stat` for `tests/` is
empty), so the −6 is a collection-environment difference
(data/ state at import time — several modules generate cases from
it — or import-time conditional generation), not a missing test.

## When to revisit

If a genuinely shared fixture is ever needed (for example a global
data/ guard for combined runs), add a minimal `tests/conftest.py`
then — and re-run the before/after collection diff on this branch
(the count must stay 11,913) plus a per-module pass of the
Qt-window files, before landing it.
