# VYUK Updates — Phase 4: apply safety (first-boot gate, reinstall rule, rollback reasons)

**Base:** branch `updates-phase03` @ `1471e1c`; work on `updates-phase04`
(commits below). **Status:** implemented + loopback/headless tests green
(25 new tests). Linux-only verification; real-Windows field check still
owed — nothing here claims it.

## 1. First-boot health gate (U-07, D-UPD-04)

**Where it hooks.** `main.py`, immediately after `apply_staged()` returns
and before the main window constructs — the gate belongs right after a
successful apply, because only then is there a new build to check. It
runs only when the result is `{"state": "applied"}` and carries no
`relaunch_bundle` (a frozen-Mac apply hands off to the new bundle
instead; the gate does not run there). The swap path itself is
untouched. The gate lives in the new module
`core/health/updater_first_boot.py` (`run_first_boot_gate(applied)`),
so it is testable without launching the app; `core/health/updater.py`
re-exports it.

**What "the existing boot checks" means — corrected against the code.**
The plan says the first launch "runs the existing boot checks". Neither
existing check can be the gate, and the code wins over the plan here:

- `gui/firstrun_g.run_boot_checks()` (LINK / MIC / VOICE / MODE) FAILS
  on healthy installs — no microphone, no brain choice yet — so it
  would roll back good updates on every fresh machine.
- `core/health/integrity.verify_install_tree()` is report-only,
  deferred until after first paint, and fails in a source checkout
  (unsigned manifest, developer-edited files). It stays a detector,
  never a gate.

So the gate is three checks that are actually about whether the NEW
tree can start, in order: (1) version proof — the live
`core/version.py` must parse and read exactly the applied version;
(2) syntax — every `.py` file in the applied inventory must compile
(the canonical broken update, a syntax error that passes SHA-256
because the zip was built with it, is caught here); (3) smoke import
— `import core.version, core.health.updater` in a subprocess with the
new tree on the path (the updater is Qt-free and stdlib-only, so a
failure means the new tree cannot load its own update machinery).
The smoke snippet imports `core.health.updater` only when the new
tree actually contains it — a minimal tree has nothing to import
there, and demanding it would fail every good update on such a tree.

**On a failed boot** the gate restores the backup tree through the
existing `_restore_from_backup()`, deletes the backup and the applied
record, clears the staging, marks the version bad (below), records
the rollback reason `would_not_start`, and stages a plain-words
notice (`data/update_startup_notice.json`) that `main.py` shows with
`HudDialog` right after `window.show()` and consumes — shown once,
never repeated.

**Fail-open.** A check that FAILS (version mismatch, syntax error,
smoke-import exit != 0) rolls back. A check that ERRORS (subprocess
timeout, unreadable file, no applied record to read the inventory
from, the smoke call raising) lets the app open anyway and logs the
reason — a slow machine is not a broken build, and the gate must
never loop into repeated rollbacks over a check it could not run.
When the applied record is missing, the syntax step is skipped and
noted (the record write is best-effort); version + smoke still run.

**Frozen builds.** The smoke import is skipped when frozen:
`sys.executable` there is the VYUK exe, not a Python interpreter,
and running it with `-c` would launch a second VYUK instead of a
smoke test. On frozen builds the gate is version + syntax only.
W-11's bundled interpreter is the path to re-enabling the smoke
import there (Phase 5 follow-up, §6).

**Rollback-loop guard (three layers).** (i) The staging was already
cleared by the successful apply, and the gate clears it again, so
the next launch has nothing to apply. (ii) The version is marked
bad (below), and `apply_staged()` refuses bad-marked staging even
if it somehow reappears. (iii) `check()` never re-offers it from
the same feed state, and `download_and_stage()` refuses to stage
it. Proven by test: after a gate rollback, a second `apply_staged()`
returns `none` and the live version is unchanged.

## 2. The bad-version store

`core/health/updater_records.py` (a leaf module — it imports only
`updater_paths`, so `updater_apply`, `updater_rollback` and
`updater_first_boot` can all use it without a cycle) owns
`data/update_bad_versions.json`, keyed by **(version, zip sha256)**:
the same version published again with different bytes is a
different feed state and may be offered again; the same bytes are
never re-offered. `check()` returns `"not_offered"` (with
`"bad_version": true` and a message naming the failed boot) for a
bad version from the same feed state — the existing honest
"not yet for this install" state, which GUI and voice already
render with no Download button. The precise feed path (which
always has the sha) is what allows a same-version fixed rebuild;
the apply path, which has only the marker, is conservative — a
fixed rebuild under the same version number is refused at apply
time, so the release rule is that a fixed build ships as a new
version. `clear_bad_version()` exists for owner recovery only; no
UI or voice path calls it.

**The applied record carries the sha now.** `_apply_staged()` writes
`"sha256": marker["sha256"]` into `data/update_applied.json`, so
the gate can mark exactly the bytes that failed. Without it the
bad store could only key on the version.

## 3. Reinstall rule (U-08/U-09) — confirmed, not built

Phase 0 A5 already proved `apply_staged()` refuses a non-newer
marker; Phase 4 re-proves it and writes the rule down. **The rule,
at the apply site in `updater_apply.py`:** a staged update survives
a keep-data reinstall ONLY while its version is still newer than
the installed build. A keep-data reinstall of a newer build over a
staged older update, a same-version reinstall, and a clock/version-
skew marker all land in the same branch: the staging is discarded
with a log line (`discarded stale staging for X (running Y)`),
nothing is applied, state `"none"` — never a downgrade, never a
surprise re-install of an old build. The journal check runs first
on purpose (a crash after the version file was copied makes the
running version look "new"; discarding the recovery as stale
would keep a mixed tree). **Hole hunt:** no other path applies a
non-newer marker — `download_and_stage()` refuses one at stage
time, and the journal-first ordering is the deliberate exception
above, not a hole. The pre-apply refusal branches (staging
verification, protected paths, staged-manifest verification) still
return `"rolled_back"` with a reason string but record no
rollback: the live tree was never touched, so there was no version
change to record. The one semantic fix found while wiring reasons:
`_perform_rollback()` used to record the journal's `from_version`
(the process `VERSION` constant); it now reads the live version
file before restoring, because the build being left is the one on
disk — identical in production, and the only honest value in a
test harness where the two differ.

## 4. Rollback reasons

**Codes:** `revoked` (pulled back), `would_not_start` (first-boot
gate), `user_requested` (the user asked), `interrupted` (mid-swap
crash recovery), `apply_failed` (mid-swap failure). One function,
`rollback_reason_sentence(code, from_version, to_version)` in
`updater_records.py`, builds the sentence every surface uses, so
the reason never drifts between surfaces — e.g. "VYUK 6.4.0
wouldn't start, so you're back on 6.3.0."

**Where each reason comes from.** `rollback_to_previous(reason=...)`
takes the reason and writes it into the rollback journal
(`reason_code`); unknown values read as `user_requested` rather
than inventing a reason. The Settings handler passes `"revoked"`
when its last check said the running version was pulled back,
else `"user_requested"`. The voice tool `rollback_update` (which
exists in the catalogue — `core/wave4f_voice_tools.py`) passes
`"user_requested"` explicitly and speaks the engine's reason
sentence. The gate records `"would_not_start"` directly;
`_recover_interrupted()` records `"interrupted"` and the mid-swap
failure branch records `"apply_failed"`. `_perform_rollback()`
reads the journal's reason on completion. The record lands in
`data/update_last_rollback.json` (`record_rollback()` /
`last_rollback()`).

**Where it is shown.** (1) The startup notice: every completed
rollback stages its sentence in `data/update_startup_notice.json`
and `main.py` shows it once after the window opens. (2) The
Settings rollback button area: a new `update_rollback_reason_label`
under the buttons (`gui/window_settings_advcards.py`), set by
`_refresh_update_buttons()` — shown only when the last rollback
landed on the build now running, so a later update does not leave
a stale reason on the card. (3) The rollback request itself: the
About label and the voice line both carry the reason sentence.
(4) After a rollback completes, the backup is deleted, so the
rollback button hides — the reason label is what remains, and
that is the point: the user sees why they are back on the old
build even though there is nothing left to roll back to.

**Mac note.** The Mac dispatch in `updater.py` forwards
`rollback_to_previous()` without the reason (the Mac rollback
journal has no reason field) — the Mac track owns adding it;
see §6.

## 5. Files changed

- `core/health/updater_records.py` — NEW (bad-version store,
  startup notice, last-rollback record, reason sentences).
- `core/health/updater_first_boot.py` — NEW (the gate).
- `core/health/updater_apply.py` — bad-staging refusal + reinstall
  rule comment, applied-record sha256, reason recording + notices
  on `_perform_rollback` / `_recover_interrupted` / mid-swap
  failure, live-version `from_version` in `_perform_rollback`.
- `core/health/updater_rollback.py` — `rollback_to_previous(reason=...)`,
  journal `reason_code`, pending result carries the reason sentence.
- `core/health/updater_check.py` — bad version from the same feed
  state returns `"not_offered"` with `"bad_version": true`.
- `core/health/updater_stage.py` — refuses to stage a bad
  (version, sha256).
- `core/health/updater.py` — re-exports (`last_rollback`,
  `rollback_reason_sentence`, `is_version_bad`, `bad_versions`,
  `run_first_boot_gate`, `read_and_clear_startup_notice`); the
  `rollback_to_previous(reason=...)` wrapper.
- `main.py` — gate hook after apply; startup notice after
  `window.show()`.
- `gui/window_settings_advcards.py` — `update_rollback_reason_label`.
- `gui/window_brain_services.py` — reason label in
  `_refresh_update_buttons()`; reason in `_on_rollback_clicked()`.
- `core/wave4f_voice_tools.py` — `rollback_update()` passes the
  reason and speaks the sentence.
- `tests/test_updates_phase4.py` — NEW, 25 tests (below).
- `VYUK-updates-phase4-note.md` — this note (in-repo copy).

## 6. Small decisions made

1. **"Existing boot checks" corrected** (see §1): neither
   `run_boot_checks()` nor `verify_install_tree()` can gate a
   rollback; the gate is version + syntax + smoke import.
2. **Bad store keyed (version, sha256), not version alone** —
   "never re-offered from the same feed state" means a different
   feed state may be offered again.
3. **Smoke import skipped on frozen builds**, not faked — a
   `-c` run against the frozen exe would launch a second VYUK.
4. **Fail-open on check errors, fail-closed on check failures.**
5. **The notice is a file, not a return value** — the apply runs
   before any window exists to show it in.
6. **Reason label shows only for the build now running** — a
   later update supersedes the record's display (the record
   itself is kept in `data/`).
7. **Pre-apply refusals record no rollback** — nothing changed
   version, so there is nothing to record.
8. **Voice rollback is `user_requested`** — the voice tool does
   not run a feed check first, so it cannot know the version was
   revoked; it says the user asked, which is true.

## Tests

New file `tests/test_updates_phase4.py` — **25 passed, 0 failed**
(`/tmp/qtvenv/bin/python -m pytest tests/test_updates_phase4.py -q`,
16.1 s; loopback feed + fake app root, offscreen Qt):

- (a) Broken syntax update (SHA + staged-manifest pass) applies,
  fails the gate, old version restored, notice says "wouldn't
  start", version marked bad, backup + applied record gone,
  second apply returns `none` (no loop). Broken-import update
  (valid syntax, missing module) rolls back via the smoke import.
  Good update passes the gate with no bad mark and no notice.
  Gate fail-open: mocked smoke timeout and mocked smoke raise
  both return `ok` with the new version live and nothing marked
  bad. Gate not applicable without a fresh apply.
  Bad version never re-offered from the same feed state
  (`not_offered` + `bad_version`); same version with different
  bytes and a newer version are both offered. Stage and apply
  both refuse a bad (version, sha).
- (b) Non-newer staged marker (6.1.0) and same-version marker
  (6.3.0) discarded at apply with the log line; staged newer
  applies; stage refuses non-newer before downloading.
- (c) User-requested rollback: pending + completed carry
  `reason_code`, the record says `6.4.0 -> 6.2.0`, the notice is
  staged once and consumed once. Revoked reason round-trips.
  Unknown reason defaults to `user_requested`. All five reason
  sentences name both versions. Interrupted apply (hand-written
  `swapping` journal) records `interrupted`. Gate rollback
  records `would_not_start`. Voice `rollback_update()` speaks
  "Rolling back to version 6.2.0 … You asked …".
  GUI (offscreen Qt): reason label shows after a recorded
  rollback, hidden with no record, hidden when stale (landed on
  a different build); rollback click passes `revoked` when the
  last check said revoked, else `user_requested`.

Regressions (same venv):

- Updater + GUI + Phase 1/2/3 + Phase 18 + Mac updater + gateB:
  `tests/test_updates_phase1_gui.py tests/test_updates_phase2_internal.py
  tests/test_updates_phase2_quiet.py tests/test_updates_phase3_engine.py
  tests/test_updates_phase3_gui.py tests/test_phase18_update.py
  tests/test_mac_phase7_updater.py tests/test_gateB.py` —
  **168 passed, 1 failed**. The failure
  (`test_gateB.InstallerDataCase.test_installer_copies_bundle_root_assets_beside_executable`)
  is pre-existing on base `1471e1c` (verified in a clean base
  worktree — same failure, installer spec datas, untouched by
  this phase).
- `tests/test_wave4e_voice.py tests/test_wave4f_voice.py
  tests/test_loophole_batch6.py` — **115 passed, 11 failed, all
  pre-existing on base** (verified in the same base worktree,
  identical 11/115): SolitaireReader ×3 + PhotoCaption ×3 ("the
  image library isn't available") and AboutCard ×5 (the mixin
  does not import in this cell — `sounddevice` missing, the
  failure Phases 2–3 already recorded). The full Settings About
  card therefore still cannot be built in this cell; the reason
  label is proven on the bare mixin, as Phases 1–3 were.
- `tests/test_packaging_drift.py` — **4 passed, 1 failed,
  pre-existing** (`test_hiddenimports_match_derived_exactly`,
  missing Mac-only modules AVFoundation/AppKit/… — the failure
  Phase 1 already recorded; the two new modules are statically
  imported, so they do not enter the derived hidden-imports
  list).

## Still owed / not verified here

- **Real-Windows field check (§7 V-U-09):** a deliberately-broken
  update on the user's PC must apply, fail boot, and open the old
  version with the notice — proven here only on loopback against
  a fake root. The frozen-build smoke-import skip (§1) also needs
  a real Windows run to confirm the gate still catches a
  syntax-broken update there (version + syntax checks run; the
  smoke import does not).
- **MainWindow-construction crashes are not covered.** The gate
  proves the new tree's files compile and its updater imports; a
  build that crashes while constructing the main window passes
  the gate and then crashes. A crash-marker (pending first-boot
  flag cleared after first paint, rollback on next launch if
  still set) is the mechanism for that — named here for Phase 5,
  not built here, because it needs the Qt timing to be right and
  must not roll back over a crash in unrelated startup code.
- **Full Settings About card build:** still blocked in this cell
  by `sounddevice`; the reason label is proven at handler level
  only.
- **Mac rollback reason:** `updater_mac`'s rollback journal has
  no reason field and the Mac dispatch drops the reason — the Mac
  track owns adding it, so a Mac rollback still says only that it
  happened, not why.
- **A fixed rebuild under the same version number is refused at
  apply time** (see §2) — deliberate, but the owner should know:
  a fixed build ships as a new version.

## Phase 5 follow-ups (named, not built)

1. V-U-09 on real Windows (above), plus the frozen smoke-import
   question: once the W-11 bundled interpreter lands, re-enable
   the smoke import on frozen builds through it.
2. Crash-marker for MainWindow-construction crashes (§ "Still
   owed"), or an explicit decision not to build it.
3. Mac rollback reason (above).
4. Phase 5's own work (zip builder, manifest builder, changelog,
   live feed) is untouched by this phase; the bad-version store
   gives the first live feed a rule it must respect — a version
   once marked bad on an install is never re-offered to it from
   the same feed state, so a re-publish of identical bytes after
   a bad rollout buys nothing.
