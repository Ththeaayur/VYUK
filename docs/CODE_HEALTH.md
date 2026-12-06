# Code health — the three fragile seams

*Phase 19 item 1 (D3). Evidence is cited, not re-pasted: the sweep
records and the Phase 10 plan carry the detail; this page names the
seams and the rule for touching them. Counts measured 2026-12-05 on
branch `wave2-track-b-phase13-19`: `core/` 996 Python files, `gui/`
192, `tests/` 579; registry 779 tools.*

## 1. The confirm / funnel gate

- **Files:** `core/confirm_gate.py` (896 lines), `core/funnel/money_guard.py`,
  `core/funnel/tool_classification.py` (`_CONFIRM_GATE_TOOLS` — the
  single source of truth for what is confirm-gated).
- **Why it is fragile:** the session-provenance lock, batch
  approvals, and approval consumption interact (Phase 10 §2/§3:
  Tier 8 finding 0j, approval-consumption clear). A change that
  looks local — a new confirm-gated tool, a new approval path —
  can silently approve something else.
- **Evidence:** `~/workspace/VYUK-debug/TIER8_FINDINGS.md` /
  `TIER8_FIXES.md`; Phase 10 plan §2 (12 L1 families).
- **Rule:** touch only with a regression test per family. A new
  confirm-gated tool must join `_CONFIRM_GATE_TOOLS` and the census
  pins (see below) in the same commit.

## 2. The resume / ledger pair

- **Files:** `core/brain/task_ledger.py`, `core/brain/checkpoint.py`,
  `core/brain/planner_rungoal.py` (retry branch), plus
  `core/brain/task_coordinator_execution.py`.
- **Why it is fragile:** long tasks survive a crash only if the
  ledger, the checkpoint, and the retry branch agree. The concrete
  lesson is in Phase 10 §3: Tier 1 fixes were lost in the Tier 8
  merged tree — **re-check merges line by line**. A merge that
  "looks clean" is not evidence.
- **Evidence:** Phase 10 plan §3 (recovery gaps); the Phase 10
  merge record in `~/workspace/VYUK-code-gaps-plan.md` §15.
- **Rule:** after any merge touching these files, re-run the
  recovery suites and diff the ledger behaviour, not just the
  tests.

## 3. The capture guard + vision ladder

- **Files:** `core/capture_guard.py` (920+ lines),
  `core/screen_qa.py`, `core/click_anywhere_tool.py`.
- **Why it is fragile:** the denylist is checked FIRST on every
  capture path and must never be moved or optimised (Phase 10 §1).
  The Phase 19 item 10 two-ring flip (purpose check + denylist
  floor) sits on top of it — the floor is the part that must never
  weaken. Callers that bypass the guard existed (Phase 10 §2 F8:
  screen-capture tools with zero mentions of
  `ensure_capture_allowed`) and were fixed; a new capture path
  that forgets the guard re-opens the hole.
- **Evidence:** Phase 10 plan §1; `~/workspace/VYUK-debug/VYUK_DEBUG_SWEEP_FINAL_REPORT.md`
  (§5, §6).
- **Rule:** any new capture/read path calls `ensure_capture_allowed`
  (or the span gates) first. A new sensitive-content class goes
  through `classify_sensitive_content`, never a private copy.

## The standing warning

**779 tools means a registry change touches everything.** The pins
live in `TOOLS_LOOPHOLES_AUDIT.md` (the `AUDIT-TOTALS` comment),
`tests/test_build_phase3.py`, and the UI count labels — update
EVERY pin when the census moves (grep for the old numbers; the
Phase 10 merge missed pins in files the builder never ran). Run
the registry import test, not just the module test.

## Docs rot (the honest limit)

This page's value decays the moment the next phase lands unless
the "plan before code" rule keeps the docs in step. The correction
pass is a per-phase habit, not a one-off: each phase plan carries
a "update the docs" line, and `ARCHITECTURE.md` carries the dated
correction note. A stranger still cannot verify on real Windows
without a Windows PC and the owner's field check — the docs can
only narrow the gap, not close it.
