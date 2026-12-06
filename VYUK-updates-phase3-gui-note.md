# VYUK Updates — Phase 3 worker B: GUI half (progress / pause / cancel, metered branch, voice, follow-ups)

**Base:** branch `updates-phase03` @ `6c8f663` (worker A's engine
half already committed there); work on the same branch, no new
branch, no rebase, no push, no merge.
**Status:** implemented + loopback/headless tests green (22 new
tests). Linux-only verification; real-Windows field check still
owed — nothing here claims it.

## 1. Progress display (U-12) — POLLING, not callback

**Choice: poll `download_progress()` on a 500 ms QTimer.**
The stage runs on a worker thread and `on_progress` fires
there, so a callback would need a signal relay to touch Qt
widgets safely; `download_progress()` is a thread-safe
snapshot the GUI thread can read directly, so a timer tick is
the smaller, safer shape. QTimer was already imported in
`gui/window_brain_services.py`. The timer starts when the
stage starts and stops on the first terminal snapshot or when
`_on_update_stage_completed` lands (which always stops it).

- `_refresh_update_progress()` (one tick): renders
  `_format_update_progress(snap)` — real bytes downloaded /
  total (or "size unknown" when total is None), percent, speed
  and ETA only when honestly computable (≥1 s elapsed and
  bytes landed, from `started_at` + `downloaded`); "Download
  paused at …" for the paused state. On a terminal state it
  stops the timer and hides the progress UI, so the staged
  line never shares the card with a progress line. On "idle"
  it keeps polling — the worker has not set the snapshot yet,
  and the stage signal always stops the timer.
- Widgets (About card, `gui/window_settings_advcards.py`):
  `update_progress_label` + Pause/Cancel row, all hidden
  until a download is staging; the staged/restart line,
  Discard button and Home-line refresh are unchanged.

## 2. Pause / Cancel

- Pause calls `pause_download()`; the button becomes Resume
  (`resume_download()`) while paused; Cancel calls
  `cancel_download()`. Both buttons are enabled only while a
  download is active (downloading/paused) and hidden otherwise.
- After cancel the card returns to the pre-download state with
  the engine's cancelled message verbatim, the Download button
  available again, and `_update_info` KEPT — re-tapping
  Download resumes from the kept `.part` (proven by a Range
  request from the kept byte offset in tests).
- Race rule: a tap on a finished download is a no-op, never an
  error — the snapshot at tap time decides; "idle" (worker not
  started yet) is a silent no-op that must NOT stop the poll
  timer.

## 3. Metered-unknown branch (U-11)

`_on_update_stage_completed` branches on `"metered_unknown"`:
the engine's message verbatim, "Download anyway" + "Not now"
buttons shown, main Download button disabled while the choice
is pending. "Download anyway" (`_on_metered_download_anyway_clicked`)
is the ONLY path that sets `allow_on_unknown_metered=True`, for
the one stage it triggers — the flag is consumed and cleared
in `_on_updates_clicked`, so a later tap can never reuse it.
"Not now" returns to the pre-download state (offer line,
Download button, `_update_info` kept) with no download
started. A plain re-tap refuses again — never an auto-retry.
If "Download anyway" then fails for another reason, that
reason is shown; the metered prompt never loops back (tested
with a 404 zip).

## 4. Voice (4a/4b)

- (4a) NEW tool `check_update_download_progress` in
  `core/update_voice_tools.py` (T0 read, registered in
  `register_all`, plus the catalogue group list, friendly
  label, snapshot, and T0 classification — the same four
  places `check_for_updates` lives). No suitable tool existed.
  Speaks real bytes/total (or "size unknown"), the state, and
  speed/ETA only when computable from `started_at` +
  `downloaded`. Never starts/pauses/cancels anything.
- (4b) `download_update` (`core/wave4f_voice_tools.py:697`)
  now reads `"message"` first (falling back to detail/error) —
  the old read dropped the refusal text for ALL staging
  errors, low-disk included. New states: `metered_unknown`
  speaks the engine's line verbatim and does NOT auto-confirm;
  `cancelled` says the download was cancelled and the partial
  file is kept. Low-disk refusal surfaces via the same
  "message" fix (tested verbatim).

## 5. Phase 2 follow-ups

- (5a) Checkbox live sync, cheapest correct version: NO
  watcher — `_refresh_early_updates_checkbox()` re-reads the
  cohorts file after every check/stage completes (and is
  callable on any card refresh/show). A voice join/leave while
  Settings is open shows on the next refresh. (Comment in
  advcards updated: "next rebuild" → "next card refresh".)
- (5b) The `not_offered` GUI branch now ends "You can join
  early updates below to get new versions sooner." The voice
  line does NOT carry the pointer, so GUI and voice no longer
  match word for word on this branch — the Phase 1 test was
  updated to assert the GUI line = voice line + pointer.
- (5c) Drift guard lives in `tests/test_packaging_drift.py`
  (the installer track's drift test — the natural home):
  `spec_datas_paths()` collects every `os.path.join` source
  in the spec's datas list (literal list + `_slim_assets_datas`)
  and the guard asserts none bundles `scripts/`. Proven live
  by a mutation test (a spec with a `scripts/` datas entry is
  flagged). `installer/vyuk.spec` itself untouched. Note:
  `a.scripts` (PyInstaller Analysis attribute) is not a datas
  source and is never collected.

## Tests

New file `tests/test_updates_phase3_gui.py` — **22 passed, 0
failed** (`/tmp/qtvenv/bin/python -m pytest
tests/test_updates_phase3_gui.py -q`, 28.3 s; trickling
loopback server + fake app root, bare mixin + real offscreen
Qt widgets):

- Progress: label shows real byte counts that increase;
  speed/ETA present once a second has elapsed; "size unknown"
  with no Content-Length and no "%"; no progress UI when idle;
  staged line replaces (never accompanies) the progress UI.
- Pause: freezes bytes, line says paused, button becomes
  Resume; resume completes with the right SHA-256 and stages.
- Cancel: cancelled message verbatim, no staged marker,
  Download available again, `_update_info` kept; re-tap
  resumes via Range from the kept `.part` and stages.
- Finished-download Pause/Cancel taps are no-ops.
- Metered-unknown: message verbatim + Download-anyway
  offered; Not-now → pre-download state with 0 zip hits;
  plain re-tap refuses again with 0 zip hits (no auto-retry);
  Download-anyway → downloads and stages; anyway-then-404
  shows the download failure, never the metered prompt again.
- Voice: progress read in idle/downloading/paused/cancelled/
  done + size-unknown + speed/ETA honesty (none without
  `started_at`); a live mid-download read; registration
  asserted; metered_unknown / cancelled / low-disk refusals
  spoken with the engine's message text; message-beats-detail
  and detail-fallback.
- Follow-ups: checkbox re-reads the cohorts file on refresh
  (voice join while open → checked); `not_offered` branch
  mentions early updates; drift-guard mutation test.

Regressions (same venv):

- `tests/test_updates_phase3_engine.py
  tests/test_updates_phase1_gui.py
  tests/test_updates_phase2_internal.py
  tests/test_updates_phase2_quiet.py tests/test_phase18_update.py
  tests/test_mac_phase7_updater.py` — **133 passed, 0 failed**.
- `tests/test_wave4f_voice.py tests/test_wave4e_voice.py` —
  **82 passed, 6 failed, all pre-existing** (SolitaireReader
  ×3 + PhotoCaption ×3, "the image library isn't available" —
  the same six Phase 2 recorded; `numpy` had to be installed
  into the scratch venv first for collection).
- `tests/test_packaging_drift.py` — **4 passed, 1 failed,
  pre-existing on base 6c8f663** (verified by `git stash`:
  `test_hiddenimports_match_derived_exactly`, missing Mac-only
  modules AVFoundation/AppKit/… — the failure Phase 1 already
  recorded; the two new scripts-guard tests pass).

## Corrections to the plan / code-wins notes

- The test harness has a dual-copy seam the plan never
  mentions: the `voice_assistant.*` alias loads a SECOND copy
  of the core tree, so `voice_assistant.core.health.updater`
  is not `core.health.updater` — the GUI worker thread reads
  the voice_assistant copies of `power_policy` /
  `resilience_power` / the pinned key / the progress snapshot.
  In production there is only one copy (the app runs as
  `voice_assistant`), so this is a test-harness artifact, not
  a product split — but the Phase 3 GUI tests patch both
  copies and poll the GUI-side snapshot (`_snap()`), or the
  worker reads the real unknown metered policy. Recorded in
  the test file (`_va_patch`).
- The test's stage-emit wait must wait for a NEW emit
  (`after=` count): the recording box keeps old emits, and
  waiting on `stage[-1]` alone returns a stale emit at once
  (caught the metered tests once; product code was correct).

## Still owed / not verified here

- **Real-Windows field check (§7):** the progress line's real
  render, Pause/Cancel taps by voice alone, the metered prompt
  on a real Windows install (unknown state is the norm there),
  the full Settings About card build (still blocked in this
  cell by `sounddevice` — the new widgets are proven only on
  the bare mixin, as Phases 1–2 were).
- A very long pause may outlive the 30 s socket timeout (the
  engine's recorded caveat): that attempt fails with the .part
  kept and the next attempt resumes — the GUI shows the
  failure line, not a pause line, in that case.
- The other worker's uncommitted files in this shared
  checkout (`gui/onboarding.py`, `gui/onboarding_flow.py`,
  `gui/pf_permissions.py`) are NOT mine and were NOT committed
  here; commits below list only Phase 3 GUI-half files.
