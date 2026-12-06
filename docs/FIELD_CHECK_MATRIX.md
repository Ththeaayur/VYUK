# VYUK field-check matrix — real-world variety

*Phase 19 item 2. One PC proves nothing: this matrix is the
per-shape pass/fail record. A shape marked pass without a run is a
failure of this item. A shape the owner cannot reach is marked
**UNREACHABLE (named reason)**, never silently dropped and never
marked pass. Every cell records hardware + OS build + scaling +
layout + pass/fail + notes, so a later run can tell whether a
failure is the shape or the build.*

## Axes

| Axis | Shapes |
|---|---|
| OS | Windows 11 (23H2/24H2 — record the build), Windows 10 (22H2, record the build) |
| Form | Laptop, desktop |
| CPU | x64, ARM64 (pass = installs + runs, OR refuses clearly — a clear refusal is a pass, a silent failure is not) |
| Display scaling | 100%, 125%, 150%, 175%, 200% (click-accuracy probe per scaling: a known button, measured landing error) |
| Monitors | 1, 2 (mixed DPI if available), 3+ if available (click-accuracy probe per monitor) |
| Network | Home broadband, no internet at first run, metered connection (updates paused — `core/power_policy.py`) |
| Account | Non-admin (the installer plan's shape), admin |
| Antivirus | Windows Defender (SmartScreen walkthrough) + each common AV the owner can reach. **R-19-2 default: Defender only, plus any AV already installed on a reachable PC — named at build time, dated.** Each AV row records: flag / no flag, and if flagged, the exact user-facing path through it. |
| User | Owner, fresh non-developer user (no help) |

## The 15 installer-plan items, mapped to shapes

From `~/workspace/VYUK-installer-plan.md` §5 (lines 297–315). Each
item names the shapes it must run on.

| # | Item | Must run on |
|---|---|---|
| 1 | Fresh Win 11 non-admin + home broadband: download to first voice task < 5 min, timed | Win 11 × non-admin × broadband × 100% |
| 2 | Same on Win 10 | Win 10 × non-admin × broadband |
| 3 | SmartScreen walkthrough by a non-developer with no help | Fresh user × Win 11 × Defender (`installer/smartscreen-note.txt` is the script: "More info" → "Run anyway", publisher "Unknown") |
| 4 | Interrupted download resumed | Broadband × laptop |
| 5 | 2 GB-free install refusal | Any (low-disk VM or constrained drive) |
| 6 | Install-over-previous with data surviving | Owner's PC |
| 7 | First run with no internet | No-internet shape |
| 8 | Kill internet mid-model-download, resume | Broadband (kill mid-download) |
| 9 | Brand-new Google account sign-in | Owner's PC |
| 10 | Forced quota error + GGUF fallback | Online shape |
| 11 | Fresh Chrome profile browser prompt | Owner's PC |
| 12 | Corrupt update, old version still opens | Owner's PC (rollback proof) |
| 13 | Uninstall leaves nothing (or only what the user kept, sized) | Owner's PC — incl. the Send-to shortcut (Phase 19 item 11) |
| 14 | Forced first-run crash dialog | Owner's PC |
| 15 | "Did it do what you asked?" — 5 fresh users, all Yes | 5 fresh users |

Plus the capability matrix (installer plan §3: signed-in × online ×
models), extended with the hardware/OS axes above, and the
click-accuracy probes: "Click the Settings button" / "Move Chrome
to monitor 2" by voice, landing error measured in pixels per
scaling and per monitor — not "looked right".

## Minimum pass for this phase

Owner's PC (all 15 items) + Win 10 shape + one non-developer
SmartScreen run + DPI 125%/150% probes + 2-monitor probe. The full
matrix is not one evening — it is a multi-session run, and this
document says so. Everything else is a row with a date or
UNREACHABLE.

## Results log (fill in at the field check)

| Date | Shape (OS / form / CPU / scaling / monitors / net / account / AV / user) | Items run | Pass | Fail | Notes (hardware, OS build, landing error) |
|---|---|---|---|---|---|
| _—_ | _—_ | _—_ | | | _No runs recorded yet._ |

## Honest limits

The owner has one PC and a friend's Mac, not a hardware lab — most
matrix cells will be UNREACHABLE at first, and that is honest, not
a failure. Antivirus behaviour changes with definitions updates: a
"no flag" result is dated, not permanent. ARM64 may only ever reach
"refuses clearly". The matrix measures variety; it does not create
it — if a shape fails, the fix is a later phase's work, filed as an
issue, not hidden.
