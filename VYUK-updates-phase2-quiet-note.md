# VYUK Updates — Phase 2 worker 2: quiet check, offer surfaces, early opt-in, voice U-13

**Base:** branch `updates-phase02` @ `c36243e` (worker 1's internal-cohort
work); work on the same branch, commits `b81cf68` + `05decb9` + tests.
**Status:** implemented + loopback/headless tests green (35 new tests).
Linux-only verification; real-Windows field check still owed — nothing
here claims it.

## 1. Quiet daily check (D-UPD-01, U-18, U-20)

**Daily-job surface — `core/desktop/job_scheduler.py`.** That is the
surface that owns the cadence, not a new ad-hoc timer and not
`core/scheduler.py` (ProactiveScheduler: reminders/routines, no cron
identity, no per-job misfire log) and not `core/brain/routine_scheduler.py`
(routines, not timed jobs). `job_scheduler` is the APScheduler-backed
engine with a persistent SQLite store, per-job ids, and the established
`ensure_*_job` shape (`scheduled_agents.ensure_nudge_job`,
`daily_count.setup_nudge_job`). The update job follows it exactly:
handler `vyuk_update_quiet_check`, one cron a day, 09:00 local time,
misfire grace 3600 s, persisted in the store so it survives a restart.

**The module — `core/health/updater_quiet_check.py`.** One module owns
cadence, gates and offer state so they cannot drift apart:

- **Cadence (U-18).** One clock, `data/update_last_check.json`
  (`checked_at` / `state` / `result` / `manual_at`), shared by the
  quiet check and the manual check — a manual tap resets the 24 h
  quiet cadence instead of causing a second fetch. Quiet check runs
  at most once a day after a completed non-error check; after a
  transport `"error"` it is due again after 1 h, so an offline
  morning does not burn the day. Manual check is always allowed but
  debounced: a tap within 60 s returns the cached result without
  fetching. The Settings button now calls `manual_check()` instead
  of `updater.check()` directly.
- **Gates.** Policy first: a positively detected metered connection
  refuses *before* any network use, and a refused quiet check touches
  neither the feed nor the ledger. Never during a voice turn — and
  the ContextVar alone cannot enforce that from the scheduler thread
  (it is thread-local, always False there), so `core/voice_origin.py`
  gained a process-wide counter (`voice_turn_active_anywhere()`:
  `voice_turn()` increments on entry, decrements on exit, nesting
  safe, exception safe). A deferred check writes nothing, so the
  next daily fire — or the boot check — tries again.
- **Boot catch-up.** `ensure_quiet_check()` (the startup hook)
  schedules the job and runs one opportunistic due-check. In
  `ServiceHost.start()` the job scheduling is synchronous but the
  boot check runs on a daemon thread — the feed check can take up to
  8 s and must never stall startup. A daily cron whose fire time
  falls while the app is closed (or mid-turn) is caught at the next
  launch instead of waiting another day. 09:00 local is the anchor;
  the boot check is what makes the time uncritical.
- **Silence.** The quiet check shows nothing itself: it only writes
  the offer file. Up to date → no offer, no toast, no sound, no
  badge. The one privacy-ledger egress line is `check()`'s own —
  verified, not assumed: a test patches `record_egress` and counts
  exactly one `("update-feed", "update-check")` line per fetch and
  zero for a skipped check.
- **Google auth (U-20).** The module never touches Google auth:
  `check()` fetches only the signed feed. A test greps the module's
  import lines for google/gemini/oauth/gmail/calendar (prose in the
  docstring is excluded — the first version of the test tripped on
  its own docstring).

## 2. Offer surfaces

**Home-surface decision (recorded in `gui/room_home.py` at the site,
and here).** Phase 1 deferred the Home one-liner because no existing
surface fits — still true of all three candidates: the old home strip
is removed, the vitals strip refreshes ~1 Hz from telemetry and would
overwrite any line written into it, and the degradation banner is
owned by the degradation module (its text, fix route, narrow-tier
behaviour). So the line gets **its own label, `homeUpdateLine`, in the
centre column directly under the degradation banner** — the banner's
slot precedent, not its widget. Why there, not above the vitals: the
banner slot costs nothing while hidden (a hidden QLabel takes no
space), its visible cost is measured (the banner's own history: a
one-line notice ~20 px, absorbed by the top stretch; the orb's
35–55% band has the slack), and the user sees it without scrolling
at every width. Above the vitals it would sit under the bottom
stretch, shrinking the stretch that holds the orb's centre, and read
as telemetry. The label is hidden whenever there is nothing to say.
It never shows a modal, never plays a sound, never steals focus, and
is set only during Home's own refresh — never by the background check
thread (the check writes `data/update_offer.json`; Home reads it).
Tapping the line opens Settings → About (`show_settings_card("About")`,
the existing card-jump seam), where Download / Discard / Roll back
already live — the line itself carries no action.

- **The line logic is pure:** `gui/room_home.update_line_for(offer,
  pending)` (Qt-free, unit-tested without a window). Offered →
  "VYUK {v} is ready — what's new, download" (plan §2.1 words);
  stepping-stone (`applies: False`) → the canonical "needs VYUK {min}
  first — install that one, then this one"; staged → "VYUK {v} is
  downloaded — restart VYUK to install it" (staged outranks the
  offer); anything else → hidden.
- **The widget:** `gui/window_home_hud._build_home_centre` builds the
  label (RichText link, accent-coloured, `linkActivated` → About);
  `_refresh_home_update_line()` reads the offer file + `pending_update()`
  and is in `_refresh_home`'s list (after the banner refresh), so the
  line tracks the offer on every Home refresh. The Settings update
  handlers (`_on_update_check_completed`, `_on_update_stage_completed`,
  rollback, discard) call it immediately via the getattr-guarded
  `_refresh_home_update_line_safe()`, so a manual check updates Home
  without waiting for the next refresh tick.
- **The Settings card carries the line meanwhile** — unchanged from
  Phase 1, plus the new checkbox below. If the Home line ever regresses,
  the offer is still visible in Settings → About.

**What is proven vs what needs the real Windows render:** the line
logic is proven pure; the widget build + refresh + tap are proven on
a bare `HomeHudMixin` with real offscreen Qt widgets (offered /
staged / hidden / tap-to-About). The full Home window was NOT
constructed headless here (it needs the whole MainWindow), so the
orb-centre band, the 1280/1920 layout at 100/125/200%, Dark/Light,
and the line's real width/wrap are **unproven until the real-Windows
render** (§7 V-U-02/V-U-04/V-U-06 rows + a Home visual pass).

## 3. Early opt-in surface (D-UPD-07)

- Settings → About gains a **"Join early updates"** `QCheckBox`
  (`gui/window_settings_advcards.py`), initial state read from the
  cohorts file at build; toggled → `_on_early_updates_toggled`
  (`gui/window_brain_services.py`) → `set_cohort_opt_in("early", …)`
  — the same seam the voice tool uses — with a re-read before
  believing it (the voice tool's A9-measure rule) and revert + reason
  in the update label on failure. "internal" is never offered: the
  toggle only ever writes "early", and `set_cohort_opt_in` refuses
  "internal" anyway. On success the checkbox itself is the
  confirmation. A voice join/leave while Settings is already open
  shows on the next rebuild (no live sync — noted, not built).
- **Voice verified, not rebuilt:** `join_early_updates`
  (`core/wave4e_voice_tools.py:294`, registered, T2 confirm-gated)
  round-trips by voice in tests (join → "You're on early updates
  now" + file has `early`; leave → off) and its registration is
  asserted via `register_all` on a stub registry. The only
  production caller of `set_cohort_opt_in` remains that voice tool
  plus this checkbox.

## 4. Voice-side U-13

`download_update` (`core/wave4f_voice_tools.py:697`) now checks
`applies` **before** staging and speaks the stepping-stone line when
the running build is below `min_version` — the same bug Phase 1
fixed on the GUI side. The line comes from `check_for_updates`
itself, which now accepts an optional pre-fetched result
(`check_for_updates(result=None)`) so the tool does not fetch the
feed a second time to render the line it already has; the default
`None` path (the registered no-arg tool) is unchanged. Note
`download_and_stage()` already refused `applies: False` at the
engine (`updater_stage.py:175-179`, "this update needs VYUK X or
newer first") — the voice fix is about speaking the right line
*instead of* walking into that refusal, not about adding a new
refusal.

## Files changed

- `core/health/updater_quiet_check.py` — NEW (cadence, quiet/manual
  check, offer file, daily job, startup hook).
- `core/voice_origin.py` — process-wide voice-turn counter.
- `core/service_host.py` — `update_quiet_check` service (job sync,
  boot check on a daemon thread; stop is a no-op — the job persists
  in the store, the engine's own stop pauses firing).
- `core/gui_facade.py` — `updater_quiet_check` + `updater_policy`
  lazy entries (+ `__all__`).
- `core/update_voice_tools.py` — `check_for_updates(result=None)`.
- `core/wave4f_voice_tools.py` — U-13 voice gate in `download_update`.
- `gui/room_home.py` — `update_line_for()` + surface decision.
- `gui/window_home_hud.py` — `homeUpdateLine` widget, refresh, tap.
- `gui/window_brain_services.py` — debounced manual check, Home-line
  refresh calls, `_on_early_updates_toggled`.
- `gui/window_settings_advcards.py` — "Join early updates" checkbox.
- `tests/test_updates_phase2_quiet.py` — NEW, 35 tests.

## Tests

New file `tests/test_updates_phase2_quiet.py` — **35 passed, 0 failed**
(`/tmp/qtvenv/bin/python -m pytest tests/test_updates_phase2_quiet.py -q`,
38.9 s; APScheduler 3.11.3 installed into the scratch venv for the
real-engine job tests; Qt offscreen):

- Voice-turn counter: visible from another thread, nested, exception-safe.
- Cadence: no double-fetch in a day; due again after 24 h; error due
  after 1 h, not before; manual check resets the quiet cadence;
  manual debounce (2nd tap in 30 s cached, 3rd after 61 s refetches).
- Voice-turn deferral: no fetch, no timestamp, no ledger line.
- Metered refusal: no fetch, no timestamp (policy patched metered).
- Silence: up-to-date → no offer; available → offer written, cleared
  by a later up-to-date check.
- Ledger: exactly one `("update-feed", "update-check")` line per fetch.
- Cohorts: early opt-in offered an early-only version at 0%; plain
  install offered neither early-only nor internal-only; internal
  still offered internal-only; early opt-in NOT offered internal-only.
- Voice U-13: `download_update` below `min_version` speaks the
  stepping-stone line and stages nothing; applies-True still stages.
- Voice early opt-in: join/leave round-trip + registration asserted.
- Home line (pure): offered / stepping-stone / staged-beats-offer / hidden.
- GUI (offscreen Qt): Home refresh shows offered/staged/hidden lines;
  tap opens About; toggle round-trips to the cohorts file; the check
  handler calls the Home refresh.
- Scheduler (real APScheduler, temp store): ensure schedules the 09:00
  cron, second call refuses "already set up", handler fires without
  raising, ServiceHost starts the service (boot check on a daemon thread).
- No-Google-import guard on the quiet-check module (import lines only).

Regressions (same venv):

- `tests/test_updates_phase1_gui.py tests/test_updates_phase2_internal.py
  tests/test_phase18_update.py tests/test_mac_phase7_updater.py` —
  **77 passed**.
- `tests/test_ret1.py tests/test_wave4a_voice.py
  tests/test_phase19_rollout_privacy.py` — **53 passed, 2 subtests passed**.
- `tests/test_wave4e_voice.py tests/test_wave4f_voice.py` — **82 passed,
  6 failed, all pre-existing on base c36243e** (verified by `git stash`):
  SolitaireReaderTests ×3 + PhotoCaptionTests ×3, "the image library
  isn't available" in this cell.
- `tests/test_loophole_batch6.py` — **33 passed, 5 failed, all
  pre-existing on base** (AboutCardTests: the mixin does not import in
  this cell — `sounddevice` missing; the full Settings About card still
  may not build here, as Phase 1 recorded. The checkbox wiring is
  therefore proven only at handler level, not by building the real card.)
- `tests/test_p2_shell_home.py` (Home HUD, adjacent to the new label):
  only the strip subset was run in the time available
  (`TestP2StripSource` + `TestP2StripWindow`: **2 passed, 1 failed**).
  The failure (`test_popover_themed_and_dot_painted`, `NameError:
  TEXT_MUTED` in `gui/status_strip.py:261`) is pre-existing by diff:
  `gui/status_strip.py` and the test file are byte-identical between
  base `c36243e` and this branch. The full file was not run (full
  MainWindow builds take >5 min in this cell).

## Corrections to the plan

None to the decisions (all D-UPD locked as (a)). Two code-wins notes:

- The plan's Phase 2 says the check runs "on the daily-job surface
  (whichever owns the daily cadence — Phase 0 names it)". Phase 0 did
  not name one; the code does: `core/desktop/job_scheduler.py` is the
  timed-job engine (the nudge/digest jobs already live there), so the
  quiet check lives there too, not on `core/scheduler.py`.
- "Never during a voice turn" is unenforceable from the scheduler
  thread with the ContextVar alone (thread-local); the process-wide
  counter in `voice_origin.py` is the mechanism that makes it true.
  The funnel marker is untouched — the ContextVar remains the only
  voice-origin signal for logging.

## Still owed / not verified here

- **Real-Windows field check (§7):** the Home line's real render
  (orb band, widths, themes), the daily job firing on a real install
  across a restart, the metered refusal on real Windows (the sensor
  is still absent per Phase 0 U-11 — the gate is wired, the detector
  is blind, so on real Windows today a metered connection fails open;
  Phase 3 owns the honest "couldn't tell" line), the 7-day Testing
  refresh-token expiry kept in mind for the beta window.
- **Full Settings About card build:** still blocked in this cell by
  `sounddevice`; the checkbox is proven at handler level only.
- **Phase 3 follow-ups (named, not built):** disk preflight + progress
  + pause/cancel (U-06/U-12); the metered-detector-or-honest-line
  decision (U-11); live sync of the early checkbox if voice joins
  while Settings is open; a one-line "Join early updates" affordance
  on the `not_offered` GUI branch (§4 target mentions it — the
  checkbox is on the same card, but the branch itself does not point
  at it yet).
