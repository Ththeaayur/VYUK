# Contributing to VYUK

This is the document a stranger follows to build, test, and change
VYUK without the owner in the room. It was written for a second
human, not for the owner. If a step below does not work exactly as
written, that is a defect in this document — fix the document, not
just your checkout.

## The hard rule (read first — it is not lore, it is the rule)

**Nothing counts as done — especially no push to main — until it is
verified on real Windows: a real Qt/window test plus a visual check
on a real Windows PC, not just AST or source tests.** Linux proves
tests and logic for Windows/Mac code, never a real click or window.
A change that passes headless Linux tests and has not been
field-checked is *code-complete*, never *done*.

**$0, both sides.** No subscription or paid tier for the end user,
no ongoing paid cost for the maintainer (no paid LLM proxy/server).
The only $5 anywhere is the Chrome Web Store one-time fee, only if
that step needs it. The $99 Apple Developer Program is out — Mac
distribution is $0 unsigned/ad-hoc.

## Clean-machine build → run → test

```bash
git clone https://github.com/Ththeaayur/VYUK
cd VYUK
git checkout main            # main is the release line; work on a branch
python -m venv .venv
.venv\Scripts\activate       # Windows; on Linux: source .venv/bin/activate
pip install -r requirements.txt
python main.py               # first run: voice setup talks you through it
```

Build the installer (Windows only — PyInstaller + Inno Setup are
Windows-only; this cannot be done on Linux):

```bash
pyinstaller --noconfirm --clean installer\vyuk.spec
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\vyuk.iss
```

(The full procedure is `installer/WINDOWS_BUILD_CHECKLIST.md` —
there is no `installer/build.py`.)

## Run this first (the test subset)

The suite is large (579 test files on branch
`wave2-track-b-phase13-19`). Run this subset first — it is the set
the Phase 10 method uses as neighbours, and it must be green before
you touch anything else. On this Linux VM the test runner is the
project venv and the Qt libs need `LD_LIBRARY_PATH` — bare `pytest`
is not on PATH, so the commands below are the ones that were
actually run (2026-12-05), not a guess:

```bash
export LD_LIBRARY_PATH=/home/hatch/workspace/qtlibs/root/usr/lib/x86_64-linux-gnu
PYTHONPATH=. QT_QPA_PLATFORM=offscreen ~/workspace/qt-venv-home-merge/bin/pytest tests/test_build_phase3.py -q
PYTHONPATH=. QT_QPA_PLATFORM=offscreen ~/workspace/qt-venv-home-merge/bin/pytest tests/test_10b_honesty.py tests/test_fast_vision_10a.py -q
```

Then the suites your change touches. The baseline rule: neighbouring
suites must be **identical to the pristine baseline** — diff the
failure sets, and verify every remaining failure is pre-existing
(it failed on the clean tree too, with the same evidence). A new
failure is your regression until proven otherwise.

## Branch / worktree rules (the 10g/10d collision lesson)

- One branch + one worktree per track. Never two agents on one
  branch, never a shared worktree.
- **No bare `git stash` / `git stash pop`, ever.** Named stashes
  only, and pop only your own — a bare-stash collision once mixed
  two agents' work.
- No push to main from a feature branch. Integration happens on an
  integration branch, in dependency order, and only after the
  field check.
- Commit often: at least one commit per plan item, with a clear
  message naming the item and what it proves.

## Plan before code

Every non-trivial change starts with a plan, written before code,
in the same shape as `~/workspace/VYUK-code-gaps-plan.md` (Phase 10)
and the phase plans in `~/workspace/VYUK-code-gaps/`: audit first
(what exists, with file:line), reuse map, what is missing and why
it is a small tweak and not a new module, honest blockers, latency
budget (MEASURED vs ESTIMATE, never presented as Windows numbers
from Linux), voice-alone runbook, done-criteria, issues log.

**Reuse-first:** compose existing tools. No new files unless
genuinely unavoidable and justified in the plan with a reuse map.
No per-task modules — the mastery list
(`~/workspace/VYUK-desktop-mastery-ideas.md`) is a test suite, not
a build list.

## The bars every change must clear

- **Voice-alone.** One voice command, whole chain, confirmations by
  voice, stop word always works.
- **Speed.** Measured timings, split VYUK-overhead vs app-time.
- **Elegance.** Every blocker gets a root-cause solution, or an
  honest statement with measured evidence that none exists.
- **Never trade honesty for speed.** Verify steps and halt-on-failure
  stay in, even when they cost seconds.

## The three fragile seams (touch only with a regression test)

See `docs/CODE_HEALTH.md` for the evidence. In short:

1. **The confirm/funnel gate** (`core/confirm_gate.py`) — session-
   provenance lock, batch approvals, approval consumption.
2. **The resume/ledger pair** (`core/brain/task_ledger.py` +
   `checkpoint.py` + `planner_rungoal.py` retry branch) — re-check
   merges line by line; a Tier 8 merge once lost Tier 1 fixes.
3. **The capture guard + vision ladder** (`core/capture_guard.py` +
   `core/screen_qa.py` + `click_anywhere_tool.py`) — the denylist
   is checked first and must never be moved or optimised.

A registry change touches everything (779 tools): run the registry
import test, not just the module test.

## Bug hunts and audits: write the list down first

Before fixing anything from a bug hunt or audit, write the full
finding list to a file: every item, its tier or severity, and the
evidence for it. Fix from that file and mark items off in it. A
list that lives only in a chat or in someone's head is lost the
moment the session ends, and the next audit has to re-hunt the
same surfaces instead of verifying the list. This rule exists
because exactly that happened: a hunt's lower-tier items were
never saved and could not be recovered.

## Where the decision history lives

The plans live outside the repo, in `~/workspace/` — linked from
the README. They are the canonical decision record: the Phase 10
plan, the phase plans (`~/workspace/VYUK-code-gaps/`), the
installer plan (`~/workspace/VYUK-installer-plan.md`), the Mac
records, the debug sweep (`~/workspace/VYUK-debug/`). If you are
about to re-litigate a decision, read the plan first — the argument
already happened, and the evidence is cited there.

## What happens if the owner stops

See `SURVIVABILITY.md`. One page, dated, no secrets in it.
