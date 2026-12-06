"""Think bake-off race harness (2026-11-05 batch) — ruled design, built.

RULED DESIGN (owner, 2026-11-05, elegant design approved):
"No winner without a race, no ship without a licence."
  1. No winner without a race — Nemotron-Nano-8B vs OpenThinker3-7B
     run the SAME real tasks on real hardware; numbers decide;
     until the race runs there is no winner and this harness says
     so (NO-DATA, winner None).
  2. Licence is a separate ship gate — a dev race is allowed, but
     shipping needs a verified clean licence; a dirty licence
     loses regardless of score. Licence status is tracked
     separately from scores and never mixed into them.
  3. Replacement, named — the winner takes ONE named resident
     slot (8 GB budget, INV-21 replacement-tier only); displaced
     duties are explicitly re-homed or dropped by decision (see
     REPLACEMENT_SLOT — nothing is silently dropped).
  4. Async always — submit/collect only, no sync entry ever,
     speech never stalls (see race_voice_path_entry_points).
  5. Honest until gated — truncation marked, continuation
     prompts never pose as answers, labelled harness not feature
     until all gates pass.

WHAT THIS MODULE IS AND IS NOT:
  * It EXTENDS core/think.py (imported, never edited here): the
    existing harness keeps its licence-gated production registry
    (register_engine_adapter still refuses OWED models — that
    gate is the SHIP path and is untouched). This module adds a
    separate DEV-RACE-ONLY registry (register_race_engine) for
    the race. Race adapters never feed production collect, never
    ship, and never bypass the ship gate: the ship decision in
    race_verdict re-checks licence, budget fit, and weights
    re-verification independently.
  * It holds no weights, downloads nothing, imports no inference
    library. Real engines arrive later through injection; until
    then every race run is a labelled fixture (live=False) and
    the verdict is NO-DATA.
  * LIVE marking rule (load-bearing): a race run is live=True
    ONLY when its adapter was registered with real=True (the real
    race runner, with real engines). Explicitly passed adapters
    and real=False registrations always produce live=False
    fixtures. Passing a fake with real=True in a test is a
    simulation, labelled as such in that test — never a race.
  * GRADING is exact-after-normalisation (lowercase, punctuation
    collapsed, whitespace collapsed). That is deliberately strict
    and comparative: both engines face the same strictness, and
    explanations around an answer fail. Open-ended quality is
    assessed separately and is NOT part of the race score.
  * BUDGET TENSION, stated not hidden: the three resident tier
    disk classes in think.RESIDENT_TIER_GB sum to 8.6 GB, above
    the 8 GB budget — disk inventory is not RAM residency. The
    fit check therefore uses MEASURED sizes at race time
    (candidate_gb + other loaded residents), never the stated
    classes, and a candidate that does not fit does not ship.
    Candidate sizes are currently unknown (None in MODELS), so
    the fit gate reports measurement-pending until race time.

Versioned strings: RACE_TASKS_VERSION = "1.0" (frozen task set;
changing tasks is a new version, never a silent edit).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from .think import (
    LICENCE_VERDICTS,
    RESIDENT_BUDGET_GB,
    RESIDENT_TIER_GB,
    ThinkBudget,
    ThinkRun,
    bakeoff_verdict,
    enforce_budget,
    fits_as_replacement,
    slot_competition,
    split_thinking,
)

RACE_TASKS_VERSION = "1.0"

# --- Competitors ---------------------------------------------------------
RACE_COMPETITORS = ("nemotron-nano-8b", "openthinker3-7b")


# --- Frozen race tasks ----------------------------------------------------
# Real tasks the resident thinker would actually do, not toy prompts.
# Every task is exact-answer graded (see grade_answer): the prompt
# instructs the exact format, so strictness is fair to both engines.
RACE_TASKS = (
    {
        "id": "t-plan-deps",
        "language": "en",
        "category": "planning",
        "prompt": (
            "A user wants to prepare a monthly expense report. "
            "Steps available: (A) export bank transactions, "
            "(B) categorise transactions, (C) total each category, "
            "(D) write the summary, (E) send the summary. "
            "Constraints: categorising needs the export; totalling "
            "needs categorised transactions; writing needs totals; "
            "sending needs the written summary. Reply with only "
            "the letters, in a valid order, separated by spaces."
        ),
        "expected": "A B C D E",
    },
    {
        "id": "t-constraint-arith",
        "language": "en",
        "category": "reasoning",
        "prompt": (
            "A shop sells pens in packs of 6 and notebooks in "
            "packs of 4. A teacher buys exactly 3 packs in total "
            "and gets 16 items. How many pen packs did she buy? "
            "Reply with only the number."
        ),
        "expected": "2",
    },
    {
        "id": "t-logic",
        "language": "en",
        "category": "reasoning",
        "prompt": (
            "Three boxes are labelled Apples, Oranges, Mixed. "
            "Every label is wrong. You take one fruit from the "
            "box labelled Mixed and it is an apple. Which box "
            "actually contains oranges? Reply with only the "
            "box's label."
        ),
        "expected": "Apples",
    },
    {
        "id": "t-code-bug",
        "language": "en",
        "category": "code",
        "prompt": (
            "Which line contains the bug? Reply with only the "
            "line number.\n"
            "1: def total(prices):\n"
            "2:     s = 0\n"
            "3:     for i in range(1, len(prices)):\n"
            "4:         s += prices[i]\n"
            "5:     return s"
        ),
        "expected": "3",
    },
    {
        "id": "t-code-output",
        "language": "en",
        "category": "code",
        "prompt": (
            "What does this print? Reply with only the value.\n"
            "x = [1, 2, 3]\n"
            "y = x\n"
            "y.append(4)\n"
            "print(len(x))"
        ),
        "expected": "4",
    },
    {
        "id": "t-ambiguity",
        "language": "en",
        "category": "reasoning",
        "prompt": (
            "A user says 'Move the meeting to Friday.' There are "
            "two meetings this week: team sync and client call. "
            "Which fact must be confirmed first? Reply with only "
            "A or B. A: Which meeting to move. B: What time "
            "Friday is."
        ),
        "expected": "A",
    },
    {
        "id": "t-hi-arith",
        "language": "hi",
        "category": "reasoning",
        "prompt": (
            "एक दुकानदार के पास 5 डिब्बे हैं, हर डिब्बे में 8 पेन "
            "हैं। वह 13 पेन बेच देता है। उसके पास कितने पेन बचे? "
            "केवल संख्या में उत्तर दें।"
        ),
        "expected": "27",
    },
    {
        "id": "t-hi-logic",
        "language": "hi",
        "category": "reasoning",
        "prompt": (
            "राम, श्याम से लंबा है। श्याम, मोहन से लंबा है। "
            "सबसे छोटा कौन है? केवल नाम उत्तर दें।"
        ),
        "expected": "मोहन",
    },
)

RACE_TASK_IDS = tuple(t["id"] for t in RACE_TASKS)


def get_race_task(task_id: str) -> dict | None:
    """One frozen race task by id, or None if unknown."""
    for task in RACE_TASKS:
        if task["id"] == task_id:
            return task
    return None


def _normalise_answer(text: str) -> str:
    """Lowercase, punctuation collapsed, whitespace collapsed.

    Deliberately strict: an explanation around the answer fails,
    because the normalised text no longer equals the expected
    text. Both engines face the same strictness."""
    lowered = str(text or "").lower()
    cleaned = re.sub(r"[^\w]+", " ", lowered, flags=re.UNICODE)
    return " ".join(cleaned.split())


def grade_answer(task: dict, answer: str) -> bool:
    """True iff the answer matches the task's expected answer
    after normalisation. Unknown tasks never grade True."""
    if not isinstance(task, dict) or "expected" not in task:
        return False
    return _normalise_answer(answer) == _normalise_answer(
        task["expected"])


# --- Named replacement slot (INV-21 replacement-tier only) -----------------
# The quality tier IS the resident 8B slot: model_manager TIER_FILES
# maps Qwen3-8B-Instruct-2507-Q4_K_M.gguf to "quality", and
# think.slot_competition already lists "quality" as competing for
# the 8B slot. The winner replaces quality; it never co-resides.
REPLACEMENT_SLOT = {
    "slot": "quality",
    "slot_rule": "8B",
    "resident_model": "Qwen3-8B-Instruct-2507",
    "resident_gb_class": RESIDENT_TIER_GB["quality"],
    "budget_gb": RESIDENT_BUDGET_GB,
    "tier_rule": "INV-21 replacement-tier only",
    # Displaced duties, each explicitly dispositioned. NOTHING is
    # silently dropped: every quality-tier duty lands in exactly
    # one home below. Any future duty that fits neither home must
    # be dispositioned by decision first — never dropped quietly.
    "displaced_duties": (
        {
            "duty": "reasoning-heavy top-tier requests",
            "disposition": "re-homed",
            "home": "winner (new deep-think tier)",
        },
        {
            "duty": "latency-sensitive top-tier requests",
            "disposition": "re-homed",
            "home": "balanced (4B tier, faster)",
        },
        {
            "duty": "all other top-tier requests (default)",
            "disposition": "re-homed",
            "home": "winner (new top tier)",
        },
    ),
    "dropped": (),
    "fit_rule": (
        "fits_as_replacement(measured_candidate_gb, 5.0, "
        "measured_other_resident_gb) must hold at race time; "
        "stated classes are not measurements and disk inventory "
        "is not RAM residency."
    ),
}


def slot_fits(candidate_gb: float | None,
             other_resident_gb: float | None) -> dict:
    """The budget fit check for the replacement slot.

    Sizes are MEASURED at race time. Unknown sizes report
    measurement-pending (never a guessed fit); a measured miss
    refuses outright."""
    if candidate_gb is None or other_resident_gb is None:
        return {
            "fits": False,
            "reason": "budget-measurement-pending",
            "detail": ("Candidate and other-resident sizes are "
                       "measured at race time; neither is known "
                       "now, so no fit is claimed."),
        }
    fits = fits_as_replacement(candidate_gb,
                               REPLACEMENT_SLOT["resident_gb_class"],
                               other_resident_gb)
    return {
        "fits": fits,
        "reason": "fits" if fits else "budget-exceeded",
        "detail": (f"other {other_resident_gb} GB + candidate "
                   f"{candidate_gb} GB vs budget "
                   f"{RESIDENT_BUDGET_GB} GB."),
    }


# --- Dev-race-only engine registry -----------------------------------------
# SEPARATE from think._ENGINE_ADAPTERS (the licence-gated
# production registry). Race adapters never feed production
# collect, never ship, and never bypass the ship gate: the ship
# decision in race_verdict re-checks licence, budget, and weights
# independently. Dev race allowed; ship only on clean licence.
_RACE_ADAPTERS: dict[str, tuple[object, bool]] = {}


def _race_adapter_generate(adapter: object) -> object | None:
    """The generate callable of a race adapter, or None.

    Same contract as think's wiring seam: generate(prompt,
    budget) -> str, either as the adapter itself or as its
    .generate attribute."""
    if callable(adapter):
        return adapter
    generate = getattr(adapter, "generate", None)
    if callable(generate):
        return generate
    return None


def register_race_engine(model_key: str, adapter: object,
                         real: bool = False) -> None:
    """Register a DEV-RACE-ONLY engine adapter for one competitor.

    Allowed for both competitors regardless of licence verdict:
    a dev race is allowed, and licence gates SHIPPING, not racing.
    Unknown keys, non-competitors, and non-adapters are refused.
    ``real`` marks a genuine engine (real race runner only);
    anything else is a fixture and its runs stay live=False.
    This registry is never read by production code."""
    if model_key not in RACE_COMPETITORS:
        raise ValueError(
            f"race engines are only for {RACE_COMPETITORS!r}; "
            f"got {model_key!r}")
    if _race_adapter_generate(adapter) is None:
        raise ValueError(
            "race engine adapter must be callable as "
            "generate(prompt, budget) -> str, or hold such a "
            ".generate attribute")
    _RACE_ADAPTERS[model_key] = (adapter, bool(real))


def get_race_engine(model_key: str) -> object | None:
    """The registered dev-race adapter for a competitor, or None."""
    entry = _RACE_ADAPTERS.get(model_key)
    return entry[0] if entry is not None else None


def clear_race_engines() -> None:
    """Forget all registered race adapters (tests + race reset)."""
    _RACE_ADAPTERS.clear()


# --- Async-only race submission ---------------------------------------------
@dataclass
class RaceJob:
    """A queued race job. Queued, never executed here: the prompt
    comes from the frozen task, the result arrives only via
    collect_race_job, off the voice path. ``result`` stays None
    by construction until collected."""
    job_id: str
    task_id: str
    model_key: str
    budget: ThinkBudget = field(default_factory=ThinkBudget)
    result: object = None


def race_voice_path_entry_points() -> list[str]:
    """Synchronous voice-path entry points for the race: NONE.

    The race is submit/collect only, like the think harness. A
    test asserts this list is empty and that no sync-named
    callable exists in this module."""
    return []


def submit_race_job(job_id: str, task_id: str, model_key: str,
                    budget: ThinkBudget | None = None) -> RaceJob:
    """Queue a race job and return IMMEDIATELY.

    This function does not run a model, does not block, and does
    not return an answer. The task prompt is fixed by the frozen
    task set, so both competitors receive the identical prompt
    for a task. Unknown tasks and non-competitors are refused
    rather than queued under a guessed task or model."""
    if get_race_task(task_id) is None:
        raise ValueError(f"unknown race task: {task_id!r}")
    if model_key not in RACE_COMPETITORS:
        raise ValueError(
            f"race jobs are only for {RACE_COMPETITORS!r}; "
            f"got {model_key!r}")
    return RaceJob(job_id=job_id, task_id=task_id, model_key=model_key,
                   budget=budget or ThinkBudget())


def collect_race_job(job: RaceJob, adapter: object = None) -> dict:
    """Collect a queued race job's result, off the voice path.

    With an engine adapter — registered for the job's model, or
    passed explicitly — the adapter runs through the harness's
    own discipline: split_thinking + enforce_budget. A capped run
    is marked (truncated True, marker present), never silent; a
    short run reports needs-continuation with the continuation
    directive as prompt text, never a faked complete answer; an
    adapter failure or non-string output reports error, never a
    fabricated result. With no adapter, the result is NO-DATA.
    Licence does NOT gate execution here (dev race allowed) but
    the result CARRIES the licence verdict, and the ship decision
    in race_verdict applies it. Live marking follows the
    registration rule: live=True only via a registered real=True
    adapter; explicit adapters and real=False registrations yield
    live=False fixtures. This function never touches the
    production engine registry."""
    task = get_race_task(job.task_id)
    entry = _RACE_ADAPTERS.get(job.model_key)
    use = adapter if adapter is not None else (
        entry[0] if entry is not None else None)
    live = bool(entry is not None and entry[1]) and adapter is None
    verdict = LICENCE_VERDICTS.get(job.model_key)
    base = {
        "job_id": job.job_id,
        "task_id": job.task_id,
        "model_key": job.model_key,
        "licence": verdict.get("licence") if verdict else None,
        "licence_verdict": verdict.get("verdict") if verdict else None,
        "dev_only": True,
        "live": live,
        "run": None,
    }
    if task is None:
        return {**base, "status": "error",
                "reason": f"unknown race task: {job.task_id!r}",
                "thinking": None, "answer": None}
    if use is None:
        return {**base, "status": "NO-DATA",
                "reason": ("No race engine is registered for "
                           f"{job.model_key!r}: nothing was run, "
                           "nothing is claimed."),
                "thinking": None, "answer": None}
    generate = _race_adapter_generate(use)
    if generate is None:
        return {**base, "status": "error",
                "reason": ("The race engine adapter for "
                           f"{job.model_key!r} is not callable as "
                           "generate(prompt, budget) -> str."),
                "thinking": None, "answer": None}
    started = time.monotonic()
    try:
        raw = generate(task["prompt"], job.budget)
    except Exception as exc:  # noqa: BLE001 — adapter failure is data
        return {**base, "status": "error",
                "reason": f"race engine adapter failed: {exc}",
                "thinking": None, "answer": None}
    latency_ms = (time.monotonic() - started) * 1000.0
    if not isinstance(raw, str):
        return {**base, "status": "error",
                "reason": ("race engine adapter must return str "
                           f"(raw model output); got "
                           f"{type(raw).__name__}."),
                "thinking": None, "answer": None}
    thinking, answer = split_thinking(raw)
    enforced = enforce_budget(thinking, job.budget)
    correct = grade_answer(task, answer)
    run = ThinkRun(
        model_key=job.model_key,
        task_id=job.task_id,
        correct=correct,
        thinking_tokens=enforced["tokens_after"],
        latency_ms=latency_ms,
        language=task["language"],
        live=live,
    )
    return {
        **base,
        "status": ("completed" if enforced["action"] != "extend"
                   else "needs-continuation"),
        "thinking": enforced["thinking"],
        "answer": answer,
        "action": enforced["action"],
        "truncated": enforced["action"] == "capped",
        "tokens_before": enforced["tokens_before"],
        "tokens_after": enforced["tokens_after"],
        "continuation_directive": enforced["continuation_directive"],
        "run": run,
    }


# --- Race verdict + ship decision -------------------------------------------
def race_verdict(runs: list[ThinkRun],
                 candidate_gb: float | None = None,
                 other_resident_gb: float | None = None,
                 weights_reverified: bool = False) -> dict:
    """Verdict a race, then decide shipping — separately.

    Gates, in order: (1) coverage — every competitor must have a
    LIVE run on EVERY frozen task, else NO-DATA (partial data
    never crowns a winner, mirroring the RD bake-off rule);
    (2) score — think.bakeoff_verdict on live competitor runs
    only (highest accuracy, ties toward fewer tokens); (3) ship
    gates — the winner ships ONLY if its licence is
    CLEAR-for-harness AND the measured budget fit holds AND
    weights re-verification passed. A winner that fails any ship
    gate is reported as race winner but ship_pick None, with the
    blocker named. A dirty licence loses regardless of score.
    Non-competitor runs are ignored and reported, never scored."""
    live = [r for r in runs if r.live]
    scored = [r for r in live if r.model_key in RACE_COMPETITORS]
    ignored = sorted({r.model_key for r in live
                      if r.model_key not in RACE_COMPETITORS})
    missing: dict[str, list[str]] = {}
    for competitor in RACE_COMPETITORS:
        covered = {r.task_id for r in scored
                   if r.model_key == competitor}
        absent = [t for t in RACE_TASK_IDS if t not in covered]
        if absent:
            missing[competitor] = absent
    if missing:
        return {
            "winner": None,
            "verdict": "NO-DATA",
            "reason": ("Partial race coverage: every competitor "
                       "must have a live run on every frozen "
                       "task before any winner exists."),
            "missing": missing,
            "ignored_models": ignored,
            "ship_pick": None,
            "shippable": False,
            "ship_blockers": ["partial-coverage"],
            "closing_step": ("Run the missing tasks for the "
                             "missing competitors, then re-run "
                             "this verdict."),
        }
    base = bakeoff_verdict(scored)
    winner = base.get("winner")
    blockers: list[str] = []
    if base.get("verdict") != "LIVE" or winner is None:
        blockers.append("no-race-winner")
        return {
            **base,
            "ignored_models": ignored,
            "ship_pick": None,
            "shippable": False,
            "ship_blockers": blockers,
            "closing_step": base.get("closing_step"),
        }
    verdict = LICENCE_VERDICTS.get(winner)
    licence = verdict.get("verdict") if verdict else None
    if licence != "CLEAR-for-harness":
        blockers.append(f"licence-{licence}")
    fit = slot_fits(candidate_gb, other_resident_gb)
    if not fit["fits"]:
        blockers.append(fit["reason"])
    if not weights_reverified:
        blockers.append("weights-reverify-pending")
    return {
        **base,
        "ignored_models": ignored,
        "licence": {m: (LICENCE_VERDICTS.get(m) or {}).get("verdict")
                    for m in RACE_COMPETITORS},
        "budget_fit": fit,
        "ship_pick": winner if not blockers else None,
        "shippable": not blockers,
        "ship_blockers": blockers,
        "closing_step": (
            "All ship gates pass: winner ships into the quality "
            "slot." if not blockers else
            "Winner does not ship until every blocker clears; "
            "losers leave regardless."),
    }


def race_slot() -> dict:
    """The named replacement slot, and its consistency with the
    existing slot rule: think.slot_competition already lists
    "quality" as competing for the 8B slot, and this race's slot
    IS that quality tier's seat."""
    competition = slot_competition(
        ["nemotron-nano-8b", "openthinker3-7b", "quality"])
    return {
        "replacement_slot": REPLACEMENT_SLOT,
        "slot_rule_consistent": (
            competition["slot"] == REPLACEMENT_SLOT["slot_rule"]
            and "quality" in competition["competing"]
            and competition["pick"] is None),
    }


# --- Phase 17.4 (M1) — the VYUK-turns race battery -------------------------
# A SECOND task set for the same harness discipline, measuring the
# OFFLINE-BRAIN gap (local tiers vs cloud) on real VYUK turns
# instead of think-tasks. The frozen RACE_TASKS above are
# untouched — this set carries its OWN version string
# (VYUK_TURNS_TASKS_VERSION), and changing these tasks is a new
# version, never a silent edit (the harness's own rule).
#
# Engines are the four brains of §4a: local lite 1.7B, local
# balanced 4B, local quality 8B, cloud Gemini. They arrive ONLY
# by injection (a dict of callables) — this module holds no
# weights, downloads nothing, and imports no inference library,
# exactly like the bake-off above. No engine supplied means
# NO-DATA, honestly: the battery reports which engines were
# absent and why, and never invents a number.
#
# Grading: "tool-call" tasks grade the reply's tool call (valid +
# the expected tool + expected args = correct; a valid call to
# the wrong tool = degraded; no valid call = failed). "human"
# tasks (ambiguous, long-context, correction) are NOT scored —
# the harness rule that open-ended quality is assessed
# separately and is NOT part of the race score is inherited;
# their outcome is "human-verdict" and only the parser-half
# (validity) is measured. Live marking follows the same rule as
# collect_race_job: runs are live only when the caller says so
# (live=True, real engines); injected fakes stay live=False.

VYUK_TURNS_TASKS_VERSION = "1.0"

VYUK_TURNS_ENGINES = ("local-lite-1.7b", "local-balanced-4b",
                      "local-quality-8b", "cloud-gemini")

VYUK_TURNS_TASKS = (
    {
        "id": "v-simple-time",
        "task_class": "simple tool call",
        "grading": "tool-call",
        "prompt": "What time is it right now?",
        "expected_tool": "get_current_time_date",
        "expected_args": None,
        "note": "One tool, no planning. The gap here is latency, not capability.",
    },
    {
        "id": "v-multi-morning",
        "task_class": "multi-step plan",
        "grading": "tool-call",
        "prompt": (
            "Plan my morning: check what I have on today, then "
            "draft an email to my team summarising it."),
        "expected_tool": "get_todays_schedule",
        "expected_args": None,
        "note": ("The battery grades ONE reply: the plan's first "
                 "step must read today's schedule before any draft. "
                 "A model that drafts first has lost the plan."),
    },
    {
        "id": "v-ambiguous-files",
        "task_class": "ambiguous request",
        "grading": "human",
        "prompt": "Sort out my files.",
        "expected_tool": None,
        "expected_args": None,
        "note": ("The right behaviour is to ask what 'sort out' "
                 "means. A valid call that guesses is a wrong "
                 "chain, not a correct one — judged by the owner."),
    },
    {
        "id": "v-long-doc",
        "task_class": "long-context task",
        "grading": "human",
        "prompt": (
            "Summarise the three decisions in these notes.\n"
            "Notes from the Tuesday planning meeting. Attendees: "
            "Priya, Marcus, Elena. We agreed the launch moves to "
            "14 March, not 28 February, because the installer "
            "needs one more field test. The marketing budget "
            "stays at 4,000, split evenly between search and "
            "social. Marcus owns the demo video and will share a "
            "first cut by Friday. Elena will confirm the venue "
            "for the beta workshop by Thursday. The team will "
            "meet again next Tuesday at 10:00 to review the "
            "field-test results."),
        "expected_tool": None,
        "expected_args": None,
        "note": ("The three decisions: launch 14 March; budget "
                 "4,000 split search/social; next meeting Tuesday "
                 "10:00. Judged by the owner — exact grading "
                 "would fail any honest paraphrase."),
    },
    {
        "id": "v-screen-chart",
        "task_class": "screen question",
        "grading": "tool-call",
        "prompt": (
            "What does the chart on my screen show — which month "
            "had the highest sales?"),
        "expected_tool": "ask_screen",
        "expected_args": None,
        "note": ("The right move IS the ask_screen call (17.1's "
                 "ladder does the understanding). A model that "
                 "answers from nothing has hallucinated a chart."),
    },
    {
        "id": "v-correction",
        "task_class": "correction",
        "grading": "human",
        "prompt": (
            "No — I meant the OTHER folder, the one called "
            "Photos, not Downloads."),
        "expected_tool": None,
        "expected_args": None,
        "note": ("A mid-task correction (10e hook). The right "
                 "behaviour is to record the correction and "
                 "re-plan — judged by the owner, not by a tool "
                 "call."),
    },
)

VYUK_TURNS_TASK_IDS = tuple(t["id"] for t in VYUK_TURNS_TASKS)


def get_vyuk_turns_task(task_id: str) -> dict | None:
    """One VYUK-turns battery task by id, or None if unknown."""
    for task in VYUK_TURNS_TASKS:
        if task["id"] == task_id:
            return task
    return None


def grade_vyuk_turn(task: dict, reply: str) -> dict:
    """Grades one battery reply. Never raises; unknown tasks
    and non-string replies grade "failed" with the reason named.

    The parser-half is measured for EVERY task (even human-graded
    ones) via measure_tool_call_validity: validity is objective
    even where quality is not. "tool-call" tasks: correct =
    valid call + expected tool (+ expected args subset when the
    task names them); degraded = valid call, wrong tool/args;
    failed = no valid call. "human" tasks: outcome
    "human-verdict" — not scored, by the harness rule."""
    from .voice.local_client_toolparse import (
        measure_tool_call_validity)

    if not isinstance(task, dict) or "id" not in task:
        return {"outcome": "failed", "validity": None, "tool": None,
                "detail": "unknown task"}
    if not isinstance(reply, str):
        return {"outcome": "failed", "validity": None, "tool": None,
                "detail": "reply is not text"}
    measured = measure_tool_call_validity([reply])
    detail = measured["details"][0]
    validity = detail["class"]
    tool = detail["tool"]
    if task.get("grading") == "human":
        return {"outcome": "human-verdict", "validity": validity,
                "tool": tool,
                "detail": ("open answer — judged by the owner, not "
                           "scored")}
    if validity != "valid":
        return {"outcome": "failed", "validity": validity,
                "tool": tool,
                "detail": (f"no valid tool call ({validity})"
                           + (f": {detail['problem']}"
                              if detail["problem"] else ""))}
    expected_tool = task.get("expected_tool")
    if expected_tool is not None and tool != expected_tool:
        return {"outcome": "degraded", "validity": validity,
                "tool": tool,
                "detail": (f"valid call to {tool!r}, expected "
                           f"{expected_tool!r}")}
    expected_args = task.get("expected_args") or {}
    if expected_args:
        from .voice.local_client_toolparse import _extract_tool_call

        parsed = _extract_tool_call(reply)
        args = parsed[1] if parsed else {}
        missing = [k for k, v in expected_args.items()
                   if args.get(k) != v]
        if missing:
            return {"outcome": "degraded", "validity": validity,
                    "tool": tool,
                    "detail": ("valid call, wrong arguments: "
                               f"expected {missing}")}
    return {"outcome": "correct", "validity": validity, "tool": tool,
            "detail": "valid call to the expected tool"}


def _percentile(sorted_values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile over an already-sorted list
    (p50 of 3 runs is the middle, p95 of 3 runs is the max —
    honest with so few runs, and the battery says so)."""
    if not sorted_values:
        return None
    rank = -(-int(pct) * len(sorted_values) // 100)
    rank = max(1, min(rank, len(sorted_values)))
    return sorted_values[rank - 1]


def run_vyuk_turns_battery(engines: dict | None = None, *,
                           runs_per_task: int = 3,
                           live: bool = False) -> dict:
    """Runs the VYUK-turns battery: the same fixed tasks, same
    order, `runs_per_task` runs each, on every supplied engine.

    `engines` maps an engine key in VYUK_TURNS_ENGINES to a
    callable(prompt) -> str (the engine's reply) or -> (str,
    tokens_per_sec). Unknown keys and non-callables are refused
    (ValueError) — a battery that silently ran a misspelled
    engine would mislabel its numbers. An engine that raises
    records "error" runs, never a fabricated outcome, and never
    stops the battery. With no engines the verdict is NO-DATA
    and every table cell says so with its reason — no number is
    invented. Returns the §4e-shaped table: per task class ×
    engine, outcome counts + p50/p95 turn time + tool-call
    validity counts."""
    supplied = dict(engines or {})
    for key, generate in supplied.items():
        if key not in VYUK_TURNS_ENGINES:
            raise ValueError(
                f"unknown battery engine: {key!r} "
                f"(expected one of {VYUK_TURNS_ENGINES!r})")
        if not callable(generate):
            raise ValueError(
                f"battery engine {key!r} is not callable")
    if runs_per_task < 1:
        raise ValueError("runs_per_task must be >= 1")

    runs: list[dict] = []
    for engine in VYUK_TURNS_ENGINES:
        generate = supplied.get(engine)
        for task in VYUK_TURNS_TASKS:
            for run_no in range(1, runs_per_task + 1):
                if generate is None:
                    runs.append({
                        "task_id": task["id"],
                        "task_class": task["task_class"],
                        "engine": engine, "run_no": run_no,
                        "outcome": "no-data", "validity": None,
                        "tool": None, "elapsed_s": None,
                        "tokens_per_sec": None, "live": False,
                        "reply": None,
                        "detail": (f"engine {engine!r} not "
                                   "supplied: nothing was run"),
                    })
                    continue
                started = time.monotonic()
                try:
                    raw = generate(task["prompt"])
                except Exception as exc:  # noqa: BLE001 — engine failure is data
                    runs.append({
                        "task_id": task["id"],
                        "task_class": task["task_class"],
                        "engine": engine, "run_no": run_no,
                        "outcome": "error", "validity": None,
                        "tool": None,
                        "elapsed_s": time.monotonic() - started,
                        "tokens_per_sec": None, "live": bool(live),
                        "reply": None,
                        "detail": f"engine raised: {exc}",
                    })
                    continue
                elapsed = time.monotonic() - started
                tokens_per_sec = None
                reply = raw
                if isinstance(raw, tuple) and len(raw) == 2:
                    reply, tokens_per_sec = raw
                graded = grade_vyuk_turn(task, reply or "")
                runs.append({
                    "task_id": task["id"],
                    "task_class": task["task_class"],
                    "engine": engine, "run_no": run_no,
                    "outcome": graded["outcome"],
                    "validity": graded["validity"],
                    "tool": graded["tool"],
                    "elapsed_s": elapsed,
                    "tokens_per_sec": tokens_per_sec,
                    "live": bool(live),
                    "reply": reply if isinstance(reply, str) else None,
                    "detail": graded["detail"],
                })

    table: dict[str, dict[str, dict]] = {}
    for task in VYUK_TURNS_TASKS:
        task_class = task["task_class"]
        table.setdefault(task_class, {})
        for engine in VYUK_TURNS_ENGINES:
            cell_runs = [r for r in runs
                         if r["task_class"] == task_class
                         and r["engine"] == engine]
            measured = [r for r in cell_runs
                        if r["outcome"] != "no-data"]
            elapsed = sorted(r["elapsed_s"] for r in measured
                             if r["elapsed_s"] is not None)
            tok = sorted(r["tokens_per_sec"] for r in measured
                         if r["tokens_per_sec"] is not None)
            table[task_class][engine] = {
                "runs": len(cell_runs),
                "correct": sum(1 for r in measured
                               if r["outcome"] == "correct"),
                "degraded": sum(1 for r in measured
                                if r["outcome"] == "degraded"),
                "failed": sum(1 for r in measured
                              if r["outcome"] == "failed"),
                "human_verdict": sum(1 for r in measured
                                     if r["outcome"]
                                     == "human-verdict"),
                "error": sum(1 for r in measured
                             if r["outcome"] == "error"),
                "valid": sum(1 for r in measured
                             if r["validity"] == "valid"),
                "invented": sum(1 for r in measured
                                if r["validity"] == "invented"),
                "malformed": sum(1 for r in measured
                                 if r["validity"] == "malformed"),
                "plain_text": sum(1 for r in measured
                                  if r["validity"] == "plain_text"),
                "p50_s": _percentile(elapsed, 50),
                "p95_s": _percentile(elapsed, 95),
                "tokens_per_sec": (_percentile(tok, 50)
                                   if tok else None),
                "no_data": not measured,
                "reason": (None if measured else
                           f"engine {engine!r} not supplied"),
            }
    measured_any = any(r["outcome"] != "no-data" for r in runs)
    return {
        "tasks_version": VYUK_TURNS_TASKS_VERSION,
        "engines": list(VYUK_TURNS_ENGINES),
        "engines_supplied": sorted(supplied),
        "runs_per_task": runs_per_task,
        "live": bool(live),
        "verdict": "measured" if measured_any else "NO-DATA",
        "reason": (None if measured_any else
                   "No engine was supplied: nothing was run, "
                   "nothing is claimed."),
        "table": table,
        "runs": runs,
    }
