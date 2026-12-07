"""The voice-wiring gate (Wave 3, wiring audit 2026-12-05).

The Phase 15 catch: 113 tests passed, but three of its five items
were libraries with no live/voice path. The wiring audit then
found the same pattern everywhere: 133 capabilities checked, 76
PASS (57%), 44 GAP (33%), 5 UNVERIFIED, 8 doc-only. The registry
census (782) cannot catch any of it -- a library module adds zero
to the census, and the last step (register()) was assumed, never
verified.

This module is the structural fix: a per-capability voice-path
test, re-run on every merge. No phase may merge as "library +
tests green" with no voice path again.

PART A -- registry completeness. For EVERY tool in the merged
registry: (1) a declaration exists (name + description + schema),
(2) the handler resolves to a callable, (3) a dispatch dry-run
through ToolRegistry.execute() reaches the handler. The dry-run
never executes a real side effect: each tool's stored handler is
swapped for a counting fake that returns a canned success, and
the original is restored immediately after (try/finally, per
tool). What the dry-run proves is that the funnel -- permission,
route, validation, confirm, limits, dispatch -- lets the call
reach the handler; what it does NOT prove is that the real
handler works (that is the real-Windows field check, a separate
bar, still owed for everything).

Dry-run conditions, all through existing test seams (no app code
was changed for this gate):
  * confirmations: confirm_gate gets an always-yes handler
    (the production confirm path still runs -- view building,
    tier/destination rules, money guard -- only the human answer
    is stubbed). A T3 tool whose dummy args name no destination
    is refused by the risk ladder before any ask (D-RISK-2), so
    the arg builder adds a destination dummy for T3 tools.
  * receipts: core.tool_receipts.disable() (tests-only seam).
  * audit chain: core.audit.configure() points records.jsonl at
    a temp dir (tests-only seam).
  * permissions: microphone + camera are granted on a TEMPORARY
    grants store (permission_grants.set_path_override, tests-only
    seam). On a fresh checkout those two fail CLOSED ("never
    granted"), which would refuse 11 tools before dispatch --
    an environment state, not a wiring gap. The override is
    cleared in tearDownModule; the real store is never touched.
    Files is deliberately NOT granted: a standing files grant
    would engage the folder-scope stage and refuse dummy paths.
  * safety budget: reset_tool_budget() every 100 dispatches
    (the documented test-harness rule for suites that execute
    tools; 120 calls / 60 s would otherwise trip mid-run).
  * the activity log still appends to data/activity.log
    (gitignored, as in every other suite that executes tools).

PART B -- capability inventory. CAPABILITIES is data in this
file, grouped by phase, seeded from the wiring audit
(~/workspace/VYUK-wiring-audit-2026-12-05.md) and the phase
plans (~/workspace/VYUK-code-gaps/phase11-plan.md ...
phase22-plan.md, ~/workspace/VYUK-build-plan.md Phases 1-8,
~/workspace/VYUK-game-playing-plan.md Phase 9). Each entry has
exactly one state:
  * WIRED -- asserted here: every listed tool is dispatch-proven
    by Part A, and every listed evidence symbol is present in
    the tree (AST check for a module-level or class-level
    def/class/assignment -- never a function-body local or an
    argument name; Wave 1 item 1e(d) tightened this after
    matched_tier passed as a local). A static pin on the
    audit's evidence, weaker than dispatch; behaviour-only
    capabilities have no tool to dispatch, so this is the
    honest check for them.
  * EXEMPT -- with a reason (GUI-only / deferred / owner-decision
    / doc-only) AND a plan/audit reference. No reason, no
    exemption. "doc-only" is the audit's own category: the plans
    themselves say voice proof does not apply.
  * KNOWN-GAP -- an already-merged phase's gap (or, for Phase 15,
    a capability wired on its branch but not yet merged here),
    with a deadline and an owner. The 4 load-bearing gaps
    (Phase 12 reflex entry, 14c calling, 10c resume, 10e
    correction) carry deadline "before Phase 16 merges" and owner
    "Wave 3 load-bearing fix-up". The rest carry deadline
    "triage after Wave 3" and owner "Wave 3 coordinator".
  * UNVERIFIED -- a wiring question the audit could not answer
    from the plans; the exact question is recorded, never
    guessed, never silently exempted.

The gate FAILS on: any entry in state GAP (unclassified -- no
state is a fail); any WIRED entry whose assertions fail; any
KNOWN-GAP past its deadline; any tool in the registry with no
inventory entry; any new capability with no entry. It PASSES on
head 1529704 with the audit's gaps recorded as KNOWN-GAP --
visible in the output, not hidden.

Deadlines, mechanically: "before Phase 16 merges" is enforced by
the Phase-16 trigger test -- the moment any Phase 16 entry flips
to WIRED (Phase 16 work landing), the four load-bearing entries
must already be WIRED. "triage after Wave 3" is a coordinator
milestone with no tree marker; the test records it and the
coordinator owns it. Milestone deadlines are coordinator-owned,
not test-enforced: the calendar-deadline test that used to check
them asserted nothing (fromisoformat raised on every milestone
string) and was deleted in Wave 1 (item 1e(b)) -- see the note
where it was. A WIRED entry must not carry an open triage
deadline at all (Wave 1 item 1e(f), D9): the only deadline a
WIRED entry may carry is a met milestone in _MET_MILESTONES,
kept as provenance.

Coverage rule: every registered tool must be named by at least
one inventory entry OR be in BASELINE_TOOLS -- the pinned
registry re-pinned by Wave 1 (862 names, the live registry at
the re-pin on 2026-12-06; generated, see the note above it). A
newly registered tool that is in neither fails the gate until
its capability gets an entry. To regenerate the baseline
after a deliberate census change, run:
    python -c "import sys; sys.path.insert(0,'.'); \
from core.funnel.tools_registry import tools; \
print(sorted(tools._tools))" > /tmp/new_baseline.txt
and paste the names in, sorted, one per line. Do NOT regenerate
it to silence a coverage failure -- the failure is the point.

Wave 1 (2026-12-06) adds the second coverage input the registry
cannot provide: a module census (TreeCoverageTests). It enumerates
every core/ + gui/ module (+ main.py, doctor.py) via the AST
import graph (static imports, register_lazy targets, the
gui_facade lazy table, dynamic pack modules, live handler
modules) and requires each module to be named by a gate entry,
reached by a registered tool / production caller, or listed in
INTERNAL_ONLY with a one-line reason. A second test requires
every row of the plan's §3 (W-01–W-96) and every entry of the
audit 2/3/4 gap lists to have a gate entry (AUDIT_GAP_COVERAGE).
Both run in this suite and are named in tests/CANONICAL_CI.md
as required on every merge.

Flipping entries (the intended workflow): a fix-up that wires a
gap flips its entry from KNOWN-GAP to WIRED (tools and/or
evidence updated to the new voice path); the post-Wave-3 triage
flips the rest to WIRED or EXEMPT. The flip-signal test fails
while a KNOWN-GAP entry's named tools are all dispatch-proven
(or its named evidence is a dispatch-proven tool's handler),
so a wired gap cannot sit unflipped. Counts are printed, never
pinned: flipping KNOWN-GAP to WIRED must NOT fail the gate.

Stdlib unittest only. Run via tests/run_tests.py (or
python -m unittest tests.test_voice_wiring_gate).
"""

from __future__ import annotations

import ast
import datetime
import pathlib
import re
import tempfile
import time
import unittest

try:
    from core import audit as _audit_mod
    from core import confirm_gate as _confirm_gate
    from core import permission_grants as _permission_grants
    from core import tool_receipts as _tool_receipts
    from core.funnel import tool_classification as _classification
    from core.funnel.tools_handlers import reset_tool_budget as _reset_budget
    from core.funnel.tools_registry import tools as _TOOLS
except Exception as exc:  # noqa: BLE001
    raise unittest.SkipTest(f"voice-wiring gate: core unavailable: {exc}")

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Part A machinery
# ---------------------------------------------------------------------------

#: The counting fake's canned result. It must NOT look like a
#: verified success for any irreversible tool: send_email's undo
#: hook records only a result string starting "Email sent to ",
#: social_send's dict path only engages for action "verify" with
#: outcome "done" -- this payload matches neither, so the dry-run
#: records nothing anywhere.
_FAKE_RESULT = {"status": "success",
                "result": "voice-wiring-gate dry run"}


def _dummy_value(spec: dict) -> object:
    """One dummy value satisfying one schema property."""
    if isinstance(spec, dict):
        enum = spec.get("enum")
        if enum:
            return enum[0]
        kind = spec.get("type")
        if isinstance(kind, list):
            kind = kind[0] if kind else None
        return {"string": "dry-run", "integer": 0, "number": 0.0,
                "boolean": False, "array": [], "object": {}}.get(
                    kind, "dry-run")
    return "dry-run"


def _dummy_args(entry: dict) -> dict:
    """Minimal valid args for one registry entry: required
    properties only, plus a destination dummy for T3 tools.

    The T3 fill exists because request_confirmation refuses a T3
    ask that cannot name its destination (D-RISK-2) before the
    handler is ever invoked -- without it, e.g. social_send
    (action prepare, no recipient) refuses as not_confirmed and
    the dry-run would report a wiring failure for a tool that is
    wired. The fill reuses the production destination keys and
    the production tier/destination functions, so it can only
    add what the real gate would accept as a destination.
    """
    params = entry.get("parameters") or {}
    props = params.get("properties") or {}
    required = params.get("required") or []
    args = {key: _dummy_value(props.get(key) or {})
            for key in required}
    try:
        tier, _reason = _classification.tool_tier(entry["name"], args)
    except Exception:  # noqa: BLE001 -- un-tierable: plain args
        tier = None
    if tier == "T3" and _classification.tier_destination(
            entry["name"], args) is None:
        for key in _classification._TIER_DESTINATION_KEYS:
            spec = props.get(key)
            if isinstance(spec, dict) and spec.get("type") == "string":
                args[key] = "dry-run"
                break
    return args


def _dispatch_dry_run(name: str) -> tuple[bool, dict]:
    """Swap one tool's handler for a counting fake, execute it
    through the funnel, restore the handler. Returns
    (handler_reached, result). Never raises for a funnel refusal
    -- the result carries it; an unexpected exception propagates
    so the test fails loudly on it."""
    entry = _TOOLS._tools[name]
    original = entry["handler"]
    calls: list[int] = []

    def _counting_fake(*_args, **_kwargs):
        calls.append(1)
        return dict(_FAKE_RESULT)

    entry["handler"] = _counting_fake
    try:
        result = _TOOLS.execute(name, _dummy_args(entry))
    finally:
        entry["handler"] = original
    if not isinstance(result, dict):
        return bool(calls), {"status": "not-a-dict",
                             "result": repr(result)[:200]}
    return bool(calls), result


# Filled by setUpModule: name -> (reached, status, kind, message).
_PART_A: dict[str, tuple[bool, str, str, str]] = {}
_PART_A_ELAPSED_S = 0.0
_PART_A_COUNT = 0


def setUpModule():  # noqa: N802 -- unittest module hook
    """Wire the test seams, then run Part A once for the module."""
    global _PART_A_ELAPSED_S, _PART_A_COUNT
    mod = globals()
    mod["_gate_tmp"] = tempfile.TemporaryDirectory()
    tmp = pathlib.Path(mod["_gate_tmp"].name)
    # Audit chain -> temp dir (never touches data/records.jsonl).
    _audit_mod.configure(path=str(tmp / "records.jsonl"))
    # Receipts off (tests-only seam).
    _tool_receipts.disable()
    # Mic + camera granted on a TEMPORARY store (see header).
    _permission_grants.set_path_override(tmp / "permission_grants.json")
    for pid in ("microphone", "camera"):
        _permission_grants.set_permission_state(pid, "granted",
                                                via="settings")
    # Confirmations: always-yes handler; silence decision logging.
    _confirm_gate.register_handler(lambda _name, _summary: True)
    mod["_orig_log_decision"] = _confirm_gate._log_decision
    _confirm_gate._log_decision = lambda *a, **k: None
    _reset_budget()
    started = time.monotonic()
    names = sorted(_TOOLS._tools)
    for index, name in enumerate(names):
        if index and index % 100 == 0:
            _reset_budget()
        reached, result = _dispatch_dry_run(name)
        _PART_A[name] = (
            reached,
            str(result.get("status", "")),
            str(result.get("kind") or ""),
            str(result.get("message", ""))[:200],
        )
    _PART_A_ELAPSED_S = time.monotonic() - started
    _PART_A_COUNT = len(names)
    _reset_budget()


def tearDownModule():  # noqa: N802 -- unittest module hook
    """Restore every seam setUpModule touched."""
    _confirm_gate.clear_handler()
    _confirm_gate._log_decision = globals()["_orig_log_decision"]
    _reset_budget()
    _tool_receipts.reset_default()
    _permission_grants.clear_path_override()
    _audit_mod.reset_configuration()
    globals()["_gate_tmp"].cleanup()


def _ast_defined_symbols(path: pathlib.Path) -> set[str]:
    """Symbols defined in one file at module level or class level:
    defs, classes and assignment targets (including dataclass
    fields and class attributes). A pin must name a real symbol at
    a call site, not a function-body local (matched_tier at
    core/brain/planner_rungoal.py:464 passed the old walk because
    it collected every Store name at any depth, including locals
    and argument names) and not an argument name. A static pin on
    the audit's evidence for behaviour-only capabilities -- it
    proves the named symbol exists in the tree, nothing about
    runtime behaviour."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 -- unreadable: no names
        return set()
    names: set[str] = set()

    def _assign_targets(target):
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                _assign_targets(elt)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            names.add(node.name)
            if isinstance(node, ast.ClassDef):
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef,
                                        ast.ClassDef)):
                        names.add(sub.name)
                    elif isinstance(sub, ast.Assign):
                        for target in sub.targets:
                            _assign_targets(target)
                    elif isinstance(sub, ast.AnnAssign) and isinstance(
                            sub.target, ast.Name):
                        names.add(sub.target.id)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                _assign_targets(target)
        elif isinstance(node, ast.AnnAssign) and isinstance(
                node.target, ast.Name):
            names.add(node.target.id)
    return names


def _handler_tool_for(rel: str, name: str):
    """Tool whose handler is `name` in module `rel` (path form), or
    None. Lazy handlers carry their target as __module__/__name__,
    and the funnel wrap preserves them, so the stored handler's
    attributes identify the target directly."""
    dotted = rel[:-3].replace("/", ".") if rel.endswith(".py") else rel
    for tool, entry in _TOOLS._tools.items():
        handler = entry.get("handler")
        if handler is None:
            continue
        if (getattr(handler, "__module__", "") == dotted
                and getattr(handler, "__name__", "") == name):
            return tool
    return None


def _evidence_present(spec: str) -> bool:
    """"path:Name" -- the file exists under the repo root and
    defines Name at module or class level (see
    _ast_defined_symbols)."""
    try:
        rel, name = spec.split(":", 1)
    except ValueError:
        return False
    return name in _ast_defined_symbols(_REPO_ROOT / rel)

# ---------------------------------------------------------------------------
# Part B -- capability inventory
# ---------------------------------------------------------------------------

#: Modules the tree census (TreeCoverageTests) found with no
#: production reach AND no gate entry — reviewed like the inventory.
#: One line per module: the reason it is legitimately internal.
#: This is data, not a place to hide shelves: anything user-facing
#: must NOT be on it — a user-facing module belongs in CAPABILITIES
#: (WIRED / KNOWN-GAP / EXEMPT), never here. Categories follow audit 4
#: part F §A5 (test rig, spec record, pilot lane, dead-by-design,
#: breadth slice, guard library, subprocess entry, shim, moved).
INTERNAL_ONLY = {
    "core.accessibility_dignity_bar": "guard library — dignity bar never consulted; not a voice surface (audit 4 part F §A5)",
    "core.audio_breadth": "Wave 4 breadth slice, stdlib-only by design (audit 4 part F §A5)",
    "core.brain.check_working": "tutor-programme lab leg only (U10); no production caller",
    "core.brain.progress_report": "tutor-programme lab leg only (U9); no production caller",
    "core.brain.spaced_repetition": "tutor-programme ReviewScheduler; only importer is core/brain/progress_report.py, itself internal (lab leg U9)",
    "core.brain.spoken_maths": "tutor-programme spoken-maths helpers; only importer is core/brain/check_working.py, itself internal (lab leg U10)",
    "core.business_vendor_counters": "pure counters, no voice surface (audit 4 part F §A5)",
    "core.continuity": "workspace/resume-note store; resume tools use their own paths (audit 4 part F §A5)",
    "core.creative_openverse_lane": "CR-6.4 pilot lane (audit 4 part F §A5)",
    "core.desktop.browser_automation": "superseded Playwright wrapper; the live browser path is core/desktop/browser_engine.py (zero importers)",
    "core.desktop.browser_pilot_licences": "licence-verdict DATA, not code that loads a browser engine (audit 4 part F §A5)",
    "core.desktop.editor_truth": "VS Code test-case helper (click-anywhere Batch 1); no production caller",
    "core.desktop.kokoro_child": "subprocess child — launched by path from core/desktop/kokoro_isolate.py, never imported",
    "core.dev_breadth": "Wave 4 breadth slice, stdlib-only by design (audit 4 part F §A5)",
    "core.developer_diagnostics": "Developer-track shelf (audit 4 part F §A5)",
    "core.developer_flake_programme": "Developer-track shelf (audit 4 part F §A5)",
    "core.dv_serial_v577": "Developer-track shelf (audit 4 part F §A5)",
    "core.fleet_smalln_maths": "pure functions, no voice surface (audit 4 part F §A5)",
    "core.gaming_detect_drive": "Gaming Pack framing, enthusiast tier (audit 4 part F §A5)",
    "core.ghost_cursor": "preview-only, no real cursor movement (audit 4 part F §A5)",
    "core.governance": "Wave 4 breadth slice, stdlib-only by design (audit 4 part F §A5)",
    "core.grounding": "Wave 4 breadth slice, stdlib-only by design (audit 4 part F §A5)",
    "core.headline_acceptance": "Wave 1/2 measurement rig, test-exercised (audit 4 part F §A5)",
    "core.k1_measurement_rig": "Wave 1/2 measurement rig, test-exercised (audit 4 part F §A5)",
    "core.loopback_worker": "subprocess worker — run as python -m core.loopback_worker from core/loopback.py (audit 4 part F §A5)",
    "core.misrouting": "Wave 1/2 measurement rig, test-exercised (audit 4 part F §A5)",
    "core.mission_contracts": "Wave 4 breadth slice, stdlib-only by design (audit 4 part F §A5)",
    "core.nongraph_memory": "Wave 4 breadth slice, stdlib-only by design (audit 4 part F §A5)",
    "core.pilot_licences_seats": "licence-verdict record, not code (audit 4 part F §A5)",
    "core.pilot_licences_sound_translation": "licence-verdict record, not code (audit 4 part F §A5)",
    "core.pilot_licences_wave7": "licence-verdict record, not code (audit 4 part F §A5)",
    "core.plan_breadth": "Wave 4 breadth slice, stdlib-only by design (audit 4 part F §A5)",
    "core.playback_licences": "licence-verdict record; nothing in it is imported by the shipped playback path (audit 4 part F §A5)",
    "core.plugin_isolation": "isolation model doc, not code (audit 4 part F §A5)",
    "core.pulse_w5": "PULSE feed attribution rules (audit 4 part F §A5)",
    "core.restic_pilot": "PILOT (evaluation only), NOT the default engine (audit 4 part F §A5)",
    "core.sandbox_light": "in-memory only, no capture/execution (audit 4 part F §A5)",
    "core.sherpa_code_path": "Sherpa-ONNX code path, no model (audit 4 part F §A5)",
    "core.skill_gallery": "dead catalogue layer — the Skills Centre GUI does not import it (audit 4 part F §A5)",
    "core.social_crisis_protocol": "guard library — crisis protocol never called; not a voice surface (audit 4 part F §A5)",
    "core.social_honesty_guards": "guard library — sycophancy lint never consulted by the brain (audit 4 part F §A5)",
    "core.sound_event_sidecar": "YAMNet sound-event sidecar machinery, opt-in only; only importer is core/sound_event_watchers.py, itself internal",
    "core.sound_event_watchers": "watcher-registration bridge; the watchers engine never calls it (audit 4 part F §A5)",
    "core.st_cite": "citation discipline; study tools never call enforce_provenance (audit 4 part F §A5)",
    "core.step_sequence": "canonical step sequences; routines/planner keep their own stores (audit 4 part F §A5)",
    "core.tc1_design_specs": "SPECS ONLY — no production code (audit 4 part F §A5)",
    "core.tool_placement": "GAPS-29 invariant checker, test-exercised (audit 4 part F §A5)",
    "core.trust_slices": "Developer-track shelf (audit 4 part F §A5)",
    "core.tts_pilot_seats": "licence-verdict record, not code (audit 4 part F §A5)",
    "core.undo_breadth": "Wave 4 breadth slice, stdlib-only by design (audit 4 part F §A5)",
    "core.visual_breadth": "Wave 4 breadth slice, stdlib-only by design (audit 4 part F §A5)",
    "core.voice_foundations": "Wave 4 breadth slice, stdlib-only by design (audit 4 part F §A5)",
    "core.voice_text_bridge": "shim to core/voice/voice_text_bridge.py (audit 4 part F §A5)",
    "core.w2_redteam": "Wave 2 red-team rig/corpus, test-exercised (audit 4 part F §A5)",
    "core.w2_rigs": "Wave 2 rig, test-exercised (audit 4 part F §A5)",
    "core.w2_trust": "Wave 2 trust rig/corpus, test-exercised (audit 4 part F §A5)",
    "core.wake_licences": "licence-verdict record, not code (audit 4 part F §A5)",
    "core.wake_trainer": "alternate trainer; shipped wake training is core/voice/wake_training.py (audit 4 part F §A5)",
    "core.wake_verifier": "alternate verifier; shipped path is core/voice/wake_training.py (audit 4 part F §A5)",
    "core.webengine_proxy": "dead by design — the globe page was its only WebEngine consumer, removed 2026-11-05 (audit 4 part F §A5)",
    "gui.connect_dialog": "Settings Connect screen; no importer — the live Connect flow is gui/browser_connect_dialog.py + onboarding",
    "gui.docking": "Qt Advanced Docking pilot — GATED, NOT LIVE",
    "gui.icon_manifest": "licence/bundling record home; resolver moved to core/icon_manifest.py (GAPS-15); no importers",
    "gui.selftest_page": "page deleted by installer Phase 2 slice A (folded into Step 3 mic page) — _SelfTestPage never constructed in production, _selftest_page stays a None sentinel; module kept test-exercised only",
}

#: Audit-gap coverage (Wave 1, plan §3 item 1a(ii)): every row
#: of the wiring-fix plan's §3 (W-01–W-96) and every entry of
#: the audit 2/3/4 gap lists maps to a gate entry, or records
#: explicitly why it has none. (source, gap_id, entry_id_or_None,
#: expected_state_or_None, note). A row with entry_id=None MUST
#: carry a note (out of scope, with the reason); a row with an
#: entry checks the entry exists and carries the expected state.
#: The test enforces the full id sets per source, so a gap can
#: only go missing by deleting its row here — in the open.
AUDIT_GAP_COVERAGE = [
    ('audit2', '1', 'p4-meeting-qa', 'WIRED', ''),
    ('audit2', '2', 'p4-meeting-actions', 'WIRED', ''),
    ('audit2', '3', 'p5-notes-ingest', 'WIRED', ''),
    ('audit2', '4', 'p5-study-qa', 'WIRED', ''),
    ('audit2', '5', 'p6-live-demo-capture', 'WIRED', ''),
    ('audit2', '6', 'p7-enter-hands-free', 'WIRED', ''),
    ('audit2', '7', 'p7-in-mode-loop', 'WIRED', ''),
    ('audit2', '8', 'p8-phone-link-call', 'WIRED', ''),
    ('audit2', '9', 'p8-phone-link-end-status', 'WIRED', ''),
    ('audit2', '10', 'p8-contacts-call-button', 'WIRED', ''),
    ('audit2', '11', 'proof5-solitaire', 'WIRED', ''),
    ('audit2', '12', 'proof6-run-my-day', 'WIRED', ''),
    ('audit2', '13', '10c-resume', 'WIRED', ''),
    ('audit2', '14', '10e-correction', 'WIRED', ''),
    ('audit2', '15', '10e-inspect-lessons', 'WIRED', ''),
    ('audit2', '16', '10e-forget-lesson', 'WIRED', ''),
    ('audit2', '17', '12-reflex-entry', 'WIRED', ''),
    ('audit2', '18', '12-reflex-timing-report', 'WIRED', ''),
    ('audit2', '19', '13-p1-research', 'WIRED', ''),
    ('audit2', '20', '13-p2-spreadsheet', 'WIRED', ''),
    ('audit2', '21', '13-p3-bugfix', 'WIRED', ''),
    ('audit2', '22', '13-p4-booking', 'WIRED', ''),
    ('audit2', '23', '14c-call-person', 'WIRED', ''),
    ('audit2', '24', '14f-undo', 'WIRED', ''),
    ('audit2', '25', 'w14-daily-nudge', 'WIRED', ''),
    ('audit2', '26', '18-4a-set-cap', 'WIRED', ''),
    ('audit2', '27', '18-4a-meter', 'WIRED', ''),
    ('audit2', '28', '18-4b-smart-routing', 'WIRED', ''),
    ('audit2', '29', '18-4c-key-test', 'WIRED', ''),
    ('audit2', '30', '18-4c-key-delete', 'WIRED', ''),
    ('audit2', '31', '18-4d-disconnect', 'WIRED', ''),
    ('audit2', '32', '18-4f-privacy-screen', 'WIRED', ''),
('audit2', '33', '18-6b-crash-dialog', 'WIRED', ''),
    ('audit2', '34', '19-3-voice-setup', 'WIRED', ''),
    ('audit2', '35', '19-6-coach', 'WIRED', ''),
    ('audit2', '36', '19-7-feedback-voice', 'WIRED', ''),
    ('audit2', '37', '19-9-early-optin', 'WIRED', ''),
    ('audit2', '38', '19-11-handed-files-voice', 'WIRED', ''),
    ('audit2', '39', '15.4-tier2-captions', 'WIRED', ''),
    ('audit2', '40', '15.4-delete-photo-index', 'WIRED', ''),
    ('audit2', '41', '15.5-second-person', 'WIRED', ''),
    ('audit2', '42', '15.5-second-person', 'WIRED', ''),
    ('audit2', '43', '15.5-second-person', 'WIRED', ''),
    ('audit2', '44', '15.5-second-person', 'WIRED', ''),
    ('audit2', '45', '15.5-second-person', 'WIRED', ''),
    ('audit2', '46', '10f-non-game-chains', 'WIRED', ''),
    ('audit2', '47', '15.1-missed-job', 'WIRED', ''),
    ('audit2', '48', '15.4-find', 'WIRED', 'folded into 15.4-find (index_photos is the voice way to build the index); no separate entry — Wave 1 G-1 fix'),
    ('audit2', '49', 'w37-away-offers', 'WIRED', ''),
    ('audit2', '50', '18-4a-meter', 'WIRED', 'same surface as gap 27 — one entry, one state (Wave 1 G-1 reconciliation; 11-spend-meter deleted)'),
    ('audit3', 'B01', 'w38-autostart', 'WIRED', ''),
    ('audit3', 'B02', 'w39-arm-watch', 'EXEMPT', ''),
    ('audit3', 'B03', 'w40-folder-watch', 'WIRED', ''),
    ('audit3', 'B04', '21-timers', 'WIRED', ''),
    ('audit3', 'B05', 'w41-forget-fact', 'WIRED', ''),
    ('audit3', 'B06', 'w42-on-this-day', 'WIRED', ''),
    ('audit3', 'B07', 'w43-review-inbox', 'WIRED', ''),
    ('audit3', 'B08', 'w44-gmail-modify', 'EXEMPT', ''),
    ('audit3', 'B09', 'w45-calendar-attendees', 'WIRED', ''),
    ('audit3', 'B10', 'w46-calendar-edit', 'WIRED', ''),
    ('audit3', 'B11', None, None, "CLOSED on main — contact_card accepts action 'delete' (audit 4 part B); the delete action rides the registered contact_card tool (baseline), so no capability entry is needed"),
    ('audit3', 'B12', 'w47-list-contacts', 'WIRED', ''),
    ('audit3', 'B13', 'w48-people-graph', 'WIRED', ''),
    ('audit3', 'B14', None, None, 'never a gap — audit 3 missed register_lazy; voice_agent IS registered (audit 4 part B correction); the tool is in the baseline, so no capability entry is needed'),
    ('audit3', 'B15', 'w49-webrtc-call', 'EXEMPT', ''),
    ('audit3', 'B16', 'w50-whatsapp-read', 'WIRED', ''),
    ('audit3', 'B17', 'w51-message-platforms', 'WIRED', ''),
    ('audit3', 'B18', '16a-smart-home', 'WIRED', ''),
    ('audit3', 'B19', 'w52-add-bookmark', 'WIRED', ''),
    ('audit3', 'B20', 'w53-grant-site', 'WIRED', ''),
    ('audit3', 'B21', 'w54-briefing-voice', 'WIRED', ''),
    ('audit3', 'B22', 'w55-updater-voice', 'WIRED', ''),
    ('audit3', 'B23', 'w56-doctor-voice', 'WIRED', ''),
    ('audit3', 'B24', 'w57-private-mode-voice', 'WIRED', ''),
    ('audit3', 'B25', 'w58-stop-goal', 'WIRED', ''),
    ('audit3', 'M01', None, None, 'CLOSED as a merge — Mac code is on main (audit 4 part F §B3); a merge fact, not a capability, so no capability entry'),
    ('audit3', 'M02', 'w59-volume-mac', 'WIRED', ''),
    ('audit3', 'M03', 'w60-mic-mute-mac', 'WIRED', ''),
    ('audit3', 'M04', 'w61-move-window-mac', 'WIRED', ''),
    ('audit3', 'M05', 'w62-winget-mac', 'EXEMPT', ''),
    ('audit3', 'M06', 'w63-tesseract-intel', 'WIRED', ''),
    ('audit3', 'M07', 'w64-host-launcher-mac', 'WIRED', ''),
    ('audit3', 'M08', 'w65-launch-app-mac', 'WIRED', ''),
    ('audit3', 'M09', 'p1-ask-screen', 'WIRED', 'tool exists on main; Mac behaviour unverified (U-MAC-1)'),
    ('audit3', 'M10', '15.2-fix-pc', 'WIRED', 'tool exists on main; Mac behaviour unverified (U-MAC-1)'),
    ('audit3', 'M11', 'p9b-play-game', 'WIRED', 'browser-profile path exists; Minesweeper profile still Windows-only; Mac behaviour unverified (U-MAC-1)'),
    ('audit3', 'M12', 'w66-host-launcher-win-hang', 'WIRED', ''),
    ('audit3', 'M13', 'p1-ask-screen', 'WIRED', 'capture routes through the probed backend grab; Mac behaviour unverified (U-MAC-1)'),
    ('audit3', 'M14', '10a-verify-after-click', 'WIRED', 'click_anywhere has a darwin path; Mac behaviour unverified (U-MAC-1)'),
    ('audit3', 'M15', '10b-screenshot-guard', 'WIRED', 'take_screenshot routes through the probed backend grab; Mac behaviour unverified (U-MAC-1)'),
    ('audit3', 'M16', 'w59-volume-mac', 'WIRED', 'same handler as M02 — one entry, one state'),
    ('audit3', 'M17', '10b-mic-unmute-gated', 'WIRED', 'mic_control works on darwin via the osascript leg; Mac behaviour unverified (U-MAC-1)'),
    ('audit3', 'M18', '12-reflex-entry', 'WIRED', 'reflex_game is registered; Minesweeper profile still Windows-only; Mac behaviour unverified (U-MAC-1)'),
    ('audit3', 'C01', 'w67-consent-scopes', 'KNOWN-GAP', 'Wave 4c audit done (~/workspace/VYUK-wiring-wave4c-scope-audit.md); copy changes blocked on the CASA route-D answer'),
    ('audit3', 'C02', 'w68-is-connected', 'WIRED', 'live probe + google_connection_status voice tool (Wave 4c)'),
    ('audit3', 'C03', 'w69-revoke-timeout', 'WIRED', 'GOOGLE_REVOKE_TIMEOUT_S = 10 s (Wave 4c)'),
    ('audit3', 'C04', 'w70-connect-google', 'WIRED', ''),
    ('audit3', 'C05', 'w71-quota-seam', 'EXEMPT', 'owner-decision'),
    ('audit3', 'C06', '15.5-second-person', 'WIRED', 'voice half closed in Wave 3b (W-30--W-34): enrol/switch/share/remove/audit are funnel tools now'),
    ('audit3', 'C07', 'w72-feed-signature', 'WIRED', 'signature verified + check_for_updates voice tool (Wave 4c); production .sig is a release-time owner step'),
    ('audit3', 'C08', 'w73-slim-installer', 'WIRED', 'slim spec + MinVersion + disk-space check (Wave 4c); slim build itself needs a real Windows run'),
    ('plan', 'W-01', 'p5-notes-ingest', 'WIRED', ''),
    ('plan', 'W-02', 'p5-study-qa', 'WIRED', ''),
    ('plan', 'W-03', 'p6-live-demo-capture', 'WIRED', ''),
    ('plan', 'W-04', 'p7-enter-hands-free', 'WIRED', ''),
    ('plan', 'W-05', 'p7-in-mode-loop', 'WIRED', ''),
    ('plan', 'W-06', 'p8-phone-link-end-status', 'WIRED', ''),
    ('plan', 'W-07', 'proof5-solitaire', 'WIRED', ''),
    ('plan', 'W-08', 'proof6-run-my-day', 'WIRED', ''),
    ('plan', 'W-09', '13-p1-research', 'WIRED', ''),
    ('plan', 'W-10', '13-p2-spreadsheet', 'WIRED', ''),
    ('plan', 'W-11', '13-p3-bugfix', 'WIRED', ''),
    ('plan', 'W-12', '13-p4-booking', 'WIRED', ''),
    ('plan', 'W-13', '14f-undo', 'WIRED', ''),
    ('plan', 'W-14', 'w14-daily-nudge', 'WIRED', ''),
    ('plan', 'W-15', '18-4a-set-cap', 'WIRED', ''),
    ('plan', 'W-16', '18-4a-meter', 'WIRED', ''),
    ('plan', 'W-17', '18-4b-smart-routing', 'WIRED', ''),
    ('plan', 'W-18', '18-4c-key-test', 'WIRED', ''),
    ('plan', 'W-19', '18-4c-key-delete', 'WIRED', ''),
    ('plan', 'W-20', '18-4d-disconnect', 'WIRED', ''),
    ('plan', 'W-21', '18-4f-privacy-screen', 'WIRED', ''),
('plan', 'W-22', '18-6b-crash-dialog', 'WIRED', ''),
    ('plan', 'W-23', '19-3-voice-setup', 'WIRED', ''),
    ('plan', 'W-24', '19-6-coach', 'WIRED', ''),
    ('plan', 'W-25', '19-7-feedback-voice', 'WIRED', ''),
    ('plan', 'W-26', '19-9-early-optin', 'WIRED', ''),
    ('plan', 'W-27', '19-11-handed-files-voice', 'WIRED', ''),
    ('plan', 'W-28', '15.4-tier2-captions', 'WIRED', ''),
    ('plan', 'W-29', '15.4-delete-photo-index', 'WIRED', ''),
    ('plan', 'W-30', '15.5-second-person', 'WIRED', ''),
    ('plan', 'W-31', '15.5-second-person', 'WIRED', ''),
    ('plan', 'W-32', '15.5-second-person', 'WIRED', ''),
    ('plan', 'W-33', '15.5-second-person', 'WIRED', ''),
    ('plan', 'W-34', '15.5-second-person', 'WIRED', ''),
    ('plan', 'W-35', '10f-non-game-chains', 'WIRED', ''),
    ('plan', 'W-36', '15.1-missed-job', 'WIRED', ''),
    ('plan', 'W-37', 'w37-away-offers', 'WIRED', ''),
    ('plan', 'W-38', 'w38-autostart', 'WIRED', ''),
    ('plan', 'W-39', 'w39-arm-watch', 'EXEMPT', ''),
    ('plan', 'W-40', 'w40-folder-watch', 'WIRED', ''),
    ('plan', 'W-41', 'w41-forget-fact', 'WIRED', ''),
    ('plan', 'W-42', 'w42-on-this-day', 'WIRED', ''),
    ('plan', 'W-43', 'w43-review-inbox', 'WIRED', ''),
    ('plan', 'W-44', 'w44-gmail-modify', 'EXEMPT', ''),
    ('plan', 'W-45', 'w45-calendar-attendees', 'WIRED', ''),
    ('plan', 'W-46', 'w46-calendar-edit', 'WIRED', ''),
    ('plan', 'W-47', 'w47-list-contacts', 'WIRED', ''),
    ('plan', 'W-48', 'w48-people-graph', 'WIRED', ''),
    ('plan', 'W-49', 'w49-webrtc-call', 'EXEMPT', ''),
    ('plan', 'W-50', 'w50-whatsapp-read', 'WIRED', ''),
    ('plan', 'W-51', 'w51-message-platforms', 'WIRED', ''),
    ('plan', 'W-52', 'w52-add-bookmark', 'WIRED', ''),
    ('plan', 'W-53', 'w53-grant-site', 'WIRED', ''),
    ('plan', 'W-54', 'w54-briefing-voice', 'WIRED', ''),
    ('plan', 'W-55', 'w55-updater-voice', 'WIRED', ''),
    ('plan', 'W-56', 'w56-doctor-voice', 'WIRED', ''),
    ('plan', 'W-57', 'w57-private-mode-voice', 'WIRED', ''),
    ('plan', 'W-58', 'w58-stop-goal', 'WIRED', ''),
    ('plan', 'W-59', 'w59-volume-mac', 'WIRED', ''),
    ('plan', 'W-60', 'w60-mic-mute-mac', 'WIRED', ''),
    ('plan', 'W-61', 'w61-move-window-mac', 'WIRED', ''),
    ('plan', 'W-62', 'w62-winget-mac', 'EXEMPT', ''),
    ('plan', 'W-63', 'w63-tesseract-intel', 'WIRED', ''),
    ('plan', 'W-64', 'w64-host-launcher-mac', 'WIRED', ''),
    ('plan', 'W-65', 'w65-launch-app-mac', 'WIRED', ''),
    ('plan', 'W-66', 'w66-host-launcher-win-hang', 'WIRED', ''),
    ('plan', 'W-67', 'w67-consent-scopes', 'KNOWN-GAP', 'Wave 4c audit done; copy changes blocked on CASA'),
    ('plan', 'W-68', 'w68-is-connected', 'WIRED', ''),
    ('plan', 'W-69', 'w69-revoke-timeout', 'WIRED', ''),
    ('plan', 'W-70', 'w70-connect-google', 'WIRED', ''),
    ('plan', 'W-71', 'w71-quota-seam', 'EXEMPT', 'owner-decision'),
    ('plan', 'W-72', 'w72-feed-signature', 'WIRED', ''),
    ('plan', 'W-73', 'w73-slim-installer', 'WIRED', ''),
    ('plan', 'W-74', 'w74-installer-voice-setup-promise', 'WIRED', ''),
    ('plan', 'W-75', 'w75-timeline-compaction', 'WIRED', ''),
    ('plan', 'W-76', 'w76-flush-session', 'WIRED', ''),
    ('plan', 'W-77', 'w77-adapter-graduate', 'WIRED', ''),
    ('plan', 'W-78', 'w78-forget-preference', 'WIRED', ''),
    ('plan', 'W-79', '17.4-offline-brain', 'EXEMPT', ''),
    ('plan', 'W-80', 'w80-video-transcribe', 'WIRED', ''),
    ('plan', 'W-81', 'w81-youtube-upload-scope', 'WIRED', ''),
    ('plan', 'W-82', 'w82-youtube-studio', 'WIRED', ''),
    ('plan', 'W-83', 'w83-2fa-digits-spoken', 'WIRED', ''),
    ('plan', 'W-84', 'w84-remote-screen-read', 'WIRED', ''),
    ('plan', 'W-85', 'w85-practice-watch-claim', 'WIRED', ''),
    ('plan', 'W-86', 'w86-mastery-boss-ledger', 'WIRED', ''),
    ('plan', 'W-87', 'w87-clicker-page', 'WIRED', ''),
    ('plan', 'W-88', 'w88-missed-approvals-voice', 'WIRED', ''),
    ('plan', 'W-89', 'w89-boot-voice', 'WIRED', ''),
    ('plan', 'W-90', 'w90-docvault', 'EXEMPT', ''),
    ('plan', 'W-91', 'w91-tax-vault', 'EXEMPT', ''),
    ('plan', 'W-92', 'w92-room-calibration', 'WIRED', ''),
    ('plan', 'W-93', 'w93-itinerary-parse', 'WIRED', ''),
    ('plan', 'W-94', 'w94-relational-memory', 'WIRED', ''),
    ('plan', 'W-95', '14d3-proactive-fire', 'WIRED', ''),
    ('plan', 'W-96', 'm1-routine-scheduler', 'WIRED', ''),
    ('audit4', 'C-16c-1', 'w75-timeline-compaction', 'WIRED', ''),
    ('audit4', 'C-16c-2', 'w76-flush-session', 'WIRED', ''),
    ('audit4', 'C-17.2-1', 'w77-adapter-graduate', 'WIRED', ''),
    ('audit4', 'C-17.3-1', 'w78-forget-preference', 'WIRED', ''),
    ('audit4', 'C-17.4-1', '17.4-offline-brain', 'EXEMPT', ''),
    ('audit4', 'D-20-1', 'w80-video-transcribe', 'WIRED', ''),
    ('audit4', 'D-20-2', 'w81-youtube-upload-scope', 'WIRED', ''),
    ('audit4', 'D-20-3', 'w82-youtube-studio', 'WIRED', ''),
    ('audit4', 'D-21-1', 'w83-2fa-digits-spoken', 'WIRED', ''),
    ('audit4', 'D-21-8', 'w84-remote-screen-read', 'WIRED', ''),
    ('audit4', 'D-22-1', 'w85-practice-watch-claim', 'WIRED', ''),
    ('audit4', 'D-22-2', 'w86-mastery-boss-ledger', 'WIRED', ''),
    ('audit4', 'D-22-3', 'w87-clicker-page', 'WIRED', ''),
    ('audit4', 'D-UI-1', 'w88-missed-approvals-voice', 'WIRED', ''),
    ('audit4', 'D-UI-2', 'w89-boot-voice', 'WIRED', ''),
    ('audit4', 'F-4-1', '15.5-second-person', 'WIRED', 're-verified, then closed in Wave 3b (W-30--W-34)'),
    ('audit4', 'F-4-2', '19-6-coach', 'WIRED', ''),
    ('audit4', 'F-4-3', 'w90-docvault', 'EXEMPT', ''),
    ('audit4', 'F-4-4', 'w91-tax-vault', 'EXEMPT', ''),
    ('audit4', 'F-4-5', 'w92-room-calibration', 'WIRED', ''),
    ('audit4', 'F-4-6', 'w93-itinerary-parse', 'WIRED', ''),
    ('audit4', 'F-4-7', 'w94-relational-memory', 'WIRED', ''),
    ('audit5', 'NG-1', 'ng1-news-voice', 'WIRED', ''),
    ('sec5', 'casa-route-d', '14a-casa-routed', 'UNVERIFIED', ''),
    ('sec5', 'homepage-privacy-urls', None, None, 'plan §5 UNVERIFIED item — Console state, not a code gap; no gate entry, tracked in the plan'),
    ('sec5', 'quota-test', None, None, 'plan §5 UNVERIFIED item — a live-run question (~10+10 cloud turns, then Console counters); no gate entry, tracked in the plan'),
    ('sec5', 'first-voice-turn', None, None, 'plan §5 UNVERIFIED item — a live-run question (fresh Windows install, first voice turn); no gate entry, tracked in the plan'),
    ('sec5', 'u-mac-1', None, None, 'plan §5 UNVERIFIED item — needs a real Mac; no gate entry, tracked in the plan'),
    ('audit5', 'NG-2', 'ng2-one-task-exception', 'WIRED', ''),
    ('audit5', 'NG-3', 'ng3-rights-ledger-list-update', 'WIRED', ''),
]

# ---------------------------------------------------------------------------
# Wave 1: tree census (plan §3 item 1a(i)) — enumerate the TREE, not the
# registry. The registry can only prove what it knows; a library-only
# module with no caller and no entry is invisible to it (audit 4 part F:
# docvault, tax_vault, room_calibration, itinerary_parse,
# social_relational_memory). This census walks every core/ + gui/ module
# (+ main.py, doctor.py) and the import graph, and every module must be
# named by a gate entry, reached by a registered tool / production caller,
# or listed in INTERNAL_ONLY. A module in none of the three fails.
# Mechanisms resolved (audit 4 part F §A + Wave 1 verification):
# static imports (incl. `from package import submodule` and
# `voice_assistant.`-prefixed imports), register_lazy(module=...) targets,
# the gui_facade _EXPORTS lazy table (relative AND absolute entries),
# dynamic __import__(f"{__package__}.{name}") pack loops (per-loop tuple
# literals), importlib.import_module with literal / relative / f-string /
# BinOp-constructed names, the gui/design_system _LAZY dict, and
# _load_rl("literal") in core/resilience/resilience_wiring.py.
# ---------------------------------------------------------------------------


def _census_modules() -> dict[str, tuple[pathlib.Path, bool]]:
    """Every tree module: dotted name -> (path, is_package_init)."""
    mods: dict[str, tuple[pathlib.Path, bool]] = {}
    for top in ("core", "gui"):
        for path in sorted((_REPO_ROOT / top).rglob("*.py")):
            rel = path.relative_to(_REPO_ROOT).with_suffix("")
            parts = rel.parts
            if parts[-1] == "__init__":
                mods[".".join(parts[:-1])] = (path, True)
            else:
                mods[".".join(parts)] = (path, False)
    for name in ("main", "doctor"):
        mods[name] = (_REPO_ROOT / (name + ".py"), False)
    return mods


def _census_package_of(mod: str, mods: dict) -> str:
    _path, is_pkg = mods[mod]
    if is_pkg:
        return mod
    return mod.rsplit(".", 1)[0] if "." in mod else ""


def _census_resolve_relative(name: str, level: int, cur_pkg: str):
    if level == 0:
        return name
    parts = cur_pkg.split(".") if cur_pkg else []
    up = level - 1
    if up > len(parts):
        return None
    base = parts[: len(parts) - up] if up else parts
    if name:
        return ".".join(base + [name]) if base else name
    return ".".join(base) if base else None


def _census_eval_str(node, env: dict, cur_pkg: str) -> set[str]:
    """Possible string values of an AST node: Constant, Name (a for-loop
    variable over a tuple literal, or __package__), f-string, BinOp +."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.Name):
        if node.id == "__package__":
            return {cur_pkg}
        return set(env.get(node.id, ()))
    if isinstance(node, ast.JoinedStr):
        out = {""}
        for part in node.values:
            if isinstance(part, ast.Constant):
                out = {s + str(part.value) for s in out}
            elif isinstance(part, ast.FormattedValue):
                vals = _census_eval_str(part.value, env, cur_pkg)
                out = {s + v for s in out for v in vals}
            else:
                return set()
        return out
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _census_eval_str(node.left, env, cur_pkg)
        right = _census_eval_str(node.right, env, cur_pkg)
        return {a + b for a in left for b in right}
    return set()


def _census_edges(mod: str, mods: dict) -> set[str]:
    """Modules `mod` reaches: static imports + the dynamic mechanisms
    above. A file that does not parse records itself in
    _CENSUS_UNPARSABLE (the test fails loudly on it) instead of
    silently shrinking coverage."""
    path, _is_pkg = mods[mod]
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError):
        _CENSUS_UNPARSABLE.add(mod)
        return set()
    cur_pkg = _census_package_of(mod, mods)
    edges: set[str] = set()

    def add(name):
        if not name:
            return
        if name == "voice_assistant":
            return
        if name.startswith("voice_assistant."):
            name = name[len("voice_assistant."):]
        edges.add(name)
        parts = name.split(".")
        for i in range(1, len(parts)):
            edges.add(".".join(parts[:i]))

    def visit(node, env):
        if isinstance(node, ast.For):
            new_env = dict(env)
            if isinstance(node.iter, (ast.Tuple, ast.List)) and isinstance(
                node.target, ast.Name
            ):
                vals = {
                    elt.value
                    for elt in node.iter.elts
                    if isinstance(elt, ast.Constant)
                    and isinstance(elt.value, str)
                }
                if vals:
                    new_env[node.target.id] = vals
            for stmt in node.body:
                visit(stmt, new_env)
            for stmt in node.orelse:
                visit(stmt, new_env)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            base = _census_resolve_relative(
                node.module or "", node.level, cur_pkg)
            if base:
                add(base)
                for alias in node.names:
                    cand = base + "." + alias.name
                    if cand.startswith("voice_assistant."):
                        cand = cand[len("voice_assistant."):]
                    if cand in mods:
                        add(cand)
        elif isinstance(node, ast.Call):
            func = node.func
            fname = None
            if isinstance(func, ast.Name):
                fname = func.id
            elif isinstance(func, ast.Attribute):
                fname = func.attr
            if fname == "register_lazy":
                mod_val = None
                for kw in node.keywords:
                    if kw.arg == "module":
                        vals = _census_eval_str(kw.value, env, cur_pkg)
                        if vals:
                            mod_val = next(iter(vals))
                if mod_val is None and len(node.args) >= 4:
                    vals = _census_eval_str(node.args[3], env, cur_pkg)
                    if vals:
                        mod_val = next(iter(vals))
                if mod_val:
                    add(mod_val)
            elif fname == "import_module":
                if node.args:
                    for val in _census_eval_str(node.args[0], env, cur_pkg):
                        if val.startswith("."):
                            pkg = cur_pkg
                            if len(node.args) >= 2:
                                pkgs = _census_eval_str(
                                    node.args[1], env, cur_pkg)
                                if pkgs:
                                    pkg = next(iter(pkgs))
                            level = len(val) - len(val.lstrip("."))
                            add(_census_resolve_relative(
                                val.lstrip("."), level, pkg) or "")
                        else:
                            add(val)
            elif fname == "__import__":
                if node.args:
                    for val in _census_eval_str(node.args[0], env, cur_pkg):
                        add(val)
            elif fname == "_load_rl":
                if node.args:
                    for val in _census_eval_str(node.args[0], env, cur_pkg):
                        add("core.resilience." + val)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if not isinstance(target, ast.Name):
                    continue
                if target.id == "_EXPORTS" and isinstance(
                        node.value, ast.Dict):
                    for v in node.value.values:
                        if (isinstance(v, ast.Tuple) and len(v.elts) >= 1
                                and isinstance(v.elts[0], ast.Constant)):
                            rel = v.elts[0].value
                            if isinstance(rel, str):
                                if rel.startswith("."):
                                    add("core" + rel)
                                elif rel == "":
                                    add("core")
                                else:
                                    add(rel)
                if target.id == "_LAZY" and isinstance(node.value, ast.Dict):
                    for v in node.value.values:
                        if isinstance(v, ast.Constant) and isinstance(
                                v.value, str):
                            add(cur_pkg + "." + v.value)
        for child in ast.iter_child_nodes(node):
            visit(child, env)

    visit(tree, {})
    return edges


_TREE_CENSUS = None

#: Modules the census could not parse (populated by _census_edges).
#: The census test fails while this is non-empty: an unparsable file
#: silently shrinks coverage, which is exactly the blind spot Wave 1
#: closes.
_CENSUS_UNPARSABLE: set[str] = set()


def _tree_census():
    """(modules, edges, reached): computed once, shared by the census
    tests. Seeds are main.py, doctor.py and every live-registry
    handler's module; reachability is a BFS over _census_edges."""
    global _TREE_CENSUS
    if _TREE_CENSUS is None:
        mods = _census_modules()
        edges = {mod: _census_edges(mod, mods) for mod in mods}
        seeds = {"main", "doctor"}
        for entry in _TOOLS._tools.values():
            handler = entry.get("handler")
            if handler is not None:
                seeds.add(getattr(handler, "__module__", "") or "")
        seeds = {s for s in seeds if s in mods}
        reached: set[str] = set()
        stack = list(seeds)
        while stack:
            mod = stack.pop()
            if mod in reached:
                continue
            reached.add(mod)
            for tgt in edges.get(mod, ()):
                if tgt in mods and tgt not in reached:
                    stack.append(tgt)
        _TREE_CENSUS = (mods, edges, reached)
    return _TREE_CENSUS


def _entry_named_modules(mods: dict) -> set[str]:
    """Modules a gate entry names: a ref containing the module's file
    path or dotted name (word-bounded, so `core.memory` does not match
    `core.memory.review_inbox`), or an evidence pin whose path is the
    module's file. This is coverage leg (i) of the census test."""
    by_relpath = {
        path.relative_to(_REPO_ROOT).as_posix(): mod
        for mod, (path, _is_pkg) in mods.items()
    }
    named: set[str] = set()
    for entry in CAPABILITIES:
        ref = entry.get("ref", "") or ""
        for rel, mod in by_relpath.items():
            if rel in ref:
                named.add(mod)
        for pin in entry.get("evidence", ()):
            pin_path = pin.split(":", 1)[0]
            if pin_path in by_relpath:
                named.add(by_relpath[pin_path])
        for mod in mods:
            if mod in ref:
                start = 0
                while True:
                    idx = ref.find(mod, start)
                    if idx < 0:
                        break
                    before = ref[idx - 1] if idx > 0 else " "
                    after = (
                        ref[idx + len(mod)]
                        if idx + len(mod) < len(ref) else " ")
                    if (before not in "._" and not before.isalnum()
                            and after not in "._"
                            and not after.isalnum()):
                        named.add(mod)
                        break
                    start = idx + 1
    return named


#: The audit-4 blind-spot hunt's five modules (plan §3 item 1a). The
#: census test asserts each of them is covered by a gate entry, so the
#: test fails while any of them lacks one.
_BLIND_SPOT_MODULES = (
    "core.docvault",
    "core.tax_vault",
    "core.room_calibration",
    "core.itinerary_parse",
    "core.social_relational_memory",
)

#: Pinned registry (862 names, sorted), re-pinned by Wave 1
#: (2026-12-06, item 1d / G-3) from the live registry on this
#: tree. The old pin was 789 names against a live 862, with a
#: comment saying 787 and a docstring saying 782. Generated from
#: the live registry -- see the module docstring for the regen
#: command. Do NOT regenerate it to silence a coverage failure.
BASELINE_TOOLS = frozenset([
    'access_record_preference',
    'access_text_clarity',
    'access_voice_first_routine',
    'access_window_describe',
    'accessconf_describe',
    'accessconf_record',
    'acronym_finder',
    'adapter_action',
    'add_border',
    'adjust_image',
    'adjust_volume',
    'agent_call',
    'air_quality_advice',
    'ambient_scene',
    'anagram_finder',
    'antic_cards_report',
    'antic_grant_status',
    'antic_suggest_cards',
    'app_crash_digest',
    'app_settings',
    'app_volume',
    'ascii_art',
    'ask_about_file',
    'ask_preference',
    'ask_screen',
    'ask_timeline',
    'asset_inventory',
    'audio_fade',
    'audio_localise',
    'audio_speed_change',
    'audio_to_midi',
    'audio_to_midi_status',
    'audio_trim',
    'backup_files',
    'backup_loss_check',
    'backup_run_status',
    'backup_status',
    'base64_codec',
    'base_convert',
    'batch_rename',
    'batch_watermark',
    'battery_drain_detective',
    'battery_health',
    'battery_info',
    'bill_calendar',
    'billing',
    'binaural_tone',
    'birthday_radar',
    'bluetooth_devices',
    'bmi_calculator',
    'bookings',
    'borrow_log',
    'breathing_guide',
    'browser_bookmarks',
    'browser_click',
    'browser_console',
    'browser_control',
    'browser_history',
    'browser_network',
    'browser_performance',
    'browser_press',
    'browser_read',
    'browser_select',
    'browser_type',
    'budget_envelope',
    'business',
    'cancel_calendar_event',
    'cancel_timer',
    'capture_route',
    'capture_window',
    'case_convert',
    'check_money_alerts',
    'check_port',
    'check_url_blocked',
    'chord_notes',
    'citation_format',
    'clean_temp_files',
    'clear_clipboard',
    'click_and_drag_path',
    'click_anywhere',
    'click_by_mark',
    'click_element',
    'click_text',
    'clipboard_files',
    'close_application',
    'coffee_ratio',
    'coin_decision',
    'color_convert',
    'color_from_image',
    'comms_check_recipient',
    'comms_draft_message',
    'comms_record_draft',
    'comms_send_readiness',
    'companion_pairing',
    'companion_status',
    'compare_files',
    'compass_bearing',
    'compliment_engine',
    'compose_song',
    'compound_growth',
    'compound_interest',
    'compress_image',
    'connect_other_pc',
    'connect_wifi',
    'contact_card',
    'context_menu_action',
    'continuous_choice_status',
    'continuous_delete_data',
    'continuous_first_open',
    'continuous_record_choice',
    'convert_image',
    'cooking_time_per_weight',
    'copy_file_to_clipboard',
    'countdown',
    'create_art',
    'create_calendar_event',
    'create_plan',
    'create_restore_point',
    'create_shortcut',
    'creative_mark_image',
    'creative_rights_add',
    'creative_rights_check',
    'creative_subtitle_edit',
    'creative_subtitle_export',
    'creative_timeline',
    'cron_explain',
    'crop_image',
    'crop_to_subject',
    'csv_column_stats',
    'csv_preview',
    'csv_query',
    'curl_cffi_read',
    'cursor_control',
    'custom_wake_model_status',
    'date_calculator',
    'day_review',
    'daylight_hours',
    'deadline_radar',
    'deals',
    'decision_log',
    'deep_research',
    'define_workflow',
    'delete_plan',
    'delete_routine',
    'delete_snippet',
    'delete_window_layout',
    'describe_camera_view',
    'desktop_control',
    'dev_codebase_qa',
    'dev_workflow',
    'diagnostics_preview',
    'dice_roller_plus',
    'disconnect_other_pc',
    'discord_presence',
    'discount_stack',
    'disk_health',
    'disk_index_status',
    'disk_speed_test',
    'disk_write_hogs',
    'dismiss_alarm',
    'display_control',
    'display_details',
    'distance_between',
    'dns_flush',
    'dns_lookup',
    'document_vault',
    'domain_lookup',
    'dough_hydration',
    'download_email_attachment',
    'download_eta',
    'download_file',
    'drag_drop_action',
    'drag_file_onto',
    'drag_mouse',
    'drive_info',
    'duotone_image',
    'duplicate_photo_finder',
    'ebook_library',
    'egg_timer_math',
    'eject_drive',
    'embed_knowledge',
    'emergency_card',
    'empty_recycle_bin',
    'enable_custom_wake_model',
    'end_focus',
    'enhance_photo',
    'ent_shelf_list',
    'env_backup',
    'env_var',
    'epoch_convert',
    'erp',
    'event_budget',
    'event_guest',
    'event_milestone',
    'event_plan',
    'event_schedule',
    'event_tickets',
    'event_vendor',
    'expense_log',
    'expiry_radar',
    'explore_app',
    'extension_approve',
    'extension_audit',
    'extension_disable',
    'extension_enable',
    'extension_register',
    'extension_revoke',
    'extension_status',
    'extract_article',
    'extract_from_text',
    'eye_rest_timer',
    'eyes_fusion',
    'eyes_kinds',
    'eyes_off',
    'eyes_on',
    'eyes_pause',
    'eyes_set_verbosity',
    'eyes_status',
    'fast_startup_control',
    'feel_orb_map',
    'feel_report',
    'feel_validate',
    'filament',
    'file_age_report',
    'file_control',
    'file_dialog_action',
    'file_hash',
    'filler_word_count',
    'filter_image',
    'filter_list_status',
    'fin_plan_record',
    'finance_playbook_add',
    'finance_playbook_curate',
    'finance_playbook_delete',
    'finance_playbook_list',
    'finance_playbook_vote',
    'find_duplicates',
    'find_files',
    'find_free_slots',
    'find_my_phone',
    'find_process_on_port',
    'firewall_control',
    'firstrun_describe',
    'firstrun_record',
    'fix_pc',
    'flashcard_add',
    'flashcard_answer',
    'flashcard_review',
    'flashcard_stats',
    'focus_score',
    'focus_session',
    'focus_status',
    'focus_timer_report',
    'focus_window_by_text',
    'folder_diff',
    'folder_outline',
    'folder_size',
    'folder_size_map',
    'folder_watch_cook',
    'forget_documents',
    'forget_lesson',
    'forget_timeline_day',
    'forget_wifi',
    'forgiving_select',
    'fortune_cookie',
    'fractal_art',
    'fuel_cost_split',
    'fund_returns',
    'game_macro_describe',
    'game_media_note',
    'game_record_gaming',
    'game_server',
    'game_session_describe',
    'garden_watering',
    'generate_beat',
    'generate_melody',
    'generate_palette',
    'generate_password',
    'generate_uuid',
    'get_active_window',
    'get_activity_log',
    'get_crypto_price',
    'get_current_time_date',
    'get_email_triage',
    'get_morning_briefing',
    'get_pixel_color',
    'get_plan',
    'get_stock_quote',
    'get_system_info',
    'get_todays_schedule',
    'get_unread_email',
    'get_upcoming_events',
    'get_weather',
    'get_window_controls',
    'gift_log',
    'glitch_image',
    'goal_tracker',
    'gpu_info',
    'grad_describe',
    'grad_record',
    'gradient_css',
    'gratitude_log',
    'grocery_list',
    'habit_checkin',
    'habit_summary',
    'habit_track',
    'haiku',
    'hangman',
    'hardware_info',
    'hardware_inventory',
    'hardware_plan',
    'hardware_record_plan',
    'hardware_safety',
    'hash_text',
    'health',
    'hibernate_setting',
    'hold_key',
    'home_control',
    'home_inventory',
    'home_list',
    'home_state',
    'hosts_view',
    'hotkey_cheatsheet',
    'hourly_rate_convert',
    'http_headers',
    'image_compare',
    'image_contact_sheet',
    'image_info',
    'improvement_propose',
    'improvement_report',
    'inbox_zero_assist',
    'index_files',
    'index_photos',
    'init_backup_repo',
    'input_attempt',
    'installer_validate',
    'interval_name',
    'invoice',
    'iot_device_state',
    'iot_local_device',
    'iot_network_check',
    'iot_record_device',
    'ip_camera',
    'ip_geolocate',
    'ip_renew',
    'ip_subnet_calc',
    'journal_action',
    'journal_prompt',
    'journey_time',
    'json_diff',
    'json_format',
    'json_query',
    'kaleidoscope_image',
    'keep_awake',
    'knowledge_embedding_status',
    'knowledge_search',
    'largest_files',
    'launch_application',
    'layover_time',
    'learnlast_report',
    'learnlast_spec',
    'legacy_record',
    'legacy_status',
    'lifeadmin',
    'link_health_check',
    'link_unshorten',
    'list_app_updates',
    'list_audio_devices',
    'list_backup_snapshots',
    'list_connections',
    'list_custom_wake_models',
    'list_documents',
    'list_drivers',
    'list_fonts',
    'list_installed_apps',
    'list_interrupted',
    'list_lessons',
    'list_local_devices',
    'list_network_shares',
    'list_plans',
    'list_printers',
    'list_proactivity_scores',
    'list_restore_points',
    'list_routines',
    'list_services',
    'list_snippets',
    'list_startup_programs',
    'list_timers',
    'list_users',
    'list_window_layouts',
    'list_workflows',
    'listen_for_sound',
    'loan_calculator',
    'loan_payment',
    'lock_screen',
    'lodging',
    'log_glass',
    'lorem_text',
    'mad_libs',
    'maintenance_due',
    'make_collage',
    'make_sprite_sheet',
    'make_wallpaper',
    'mastery_ledger',
    'mastery_practice',
    'mastery_report',
    'mastery_review',
    'mastery_table',
    'mcp_registry',
    'meal_rotation',
    'media_chat',
    'media_control',
    'meeting_cost',
    'meeting_prep_card',
    'meeting_question',
    'meeting_status',
    'menu_action',
    'merge_pdfs',
    'metronome',
    'metronome_bpm',
    'mic_check',
    'mic_control',
    'miss_capability_map',
    'miss_compound',
    'miss_to_playbook_steps',
    'mission_build_brief',
    'mission_build_plan',
    'mission_evidence_board',
    'mission_journal_append',
    'mission_journal_entry',
    'mission_run_job',
    'mnemonic_maker',
    'modifier_drag',
    'monitor_action',
    'monitor_control',
    'mood_log',
    'mood_trend',
    'moon_phase',
    'morse_translate',
    'mouse_control',
    'mouse_settings',
    'move_window_to_monitor',
    'multiverse_compile',
    'multiverse_compile_report',
    'multiverse_plan',
    'music_trivia',
    'mutual_fund_nav',
    'my_data',
    'name_generator',
    'nato_spell',
    'net_network_descriptor',
    'net_network_status',
    'net_readonly_check',
    'net_record_network',
    'network_adapters',
    'network_control',
    'network_quality',
    'next_slide',
    'note_frequency',
    'notes',
    'notify_my_phone',
    'notify_user',
    'number_guess',
    'occluded_capture',
    'ocr_file',
    'ocr_screen',
    'offline_brain_race',
    'ollama_delete',
    'ollama_pull',
    'ollama_status',
    'open_path',
    'open_settings_page',
    'open_shared_doc',
    'open_url',
    'optimise',
    'organise_photos',
    'oven_temp_convert',
    'overdue_promises',
    'packing_list',
    'page_change_summary',
    'page_watch',
    'page_word_search',
    'palette_image',
    'pantry_check',
    'passive_voice_check',
    'password_strength',
    'paste_snippet',
    'paste_text',
    'path_audit',
    'pdf_extract_images',
    'pdf_info',
    'pdf_merge_bookmarks',
    'pdf_split_by_text',
    'peripheral_roll_call',
    'personal_skills',
    'pet_feeding_log',
    'phase5_interface_describe',
    'phase5_report',
    'phone_link_call',
    'phone_notifications',
    'photo_face_blur',
    'pilot_bench',
    'pilot_build_steps',
    'pilot_dev_workflow',
    'pilot_record_pilot',
    'pilot_review_note',
    'pilot_revision_plan',
    'pilot_study_session',
    'ping_host',
    'pixelate_image',
    'plant_care_log',
    'plat_tools_record',
    'play_game',
    'play_music',
    'pomodoro',
    'port_roundtrip',
    'portfolio_tracker',
    'power_control',
    'power_plans',
    'power_requests',
    'practice_log',
    'preference_status',
    'presence_report',
    'present_file',
    'press_hotkey',
    'preview_photo_organisation',
    'price_per_unit',
    'price_watch',
    'print_file',
    'print_this',
    'printer_status',
    'privacy_usage',
    'proactivity_bench_results',
    'process_control',
    'prompt_tune',
    'public_ip',
    'qr_decode_image',
    'quick_math',
    'quiz_me',
    'quote_of_morning',
    'quote_vault',
    'rain_from_forecast',
    'random_choice',
    'read_clipboard',
    'read_file',
    'read_page_aloud',
    'read_pdf_text',
    'read_selection_aloud',
    'read_signin_code',
    'reading_level',
    'reading_list',
    'reading_time',
    'recall_day',
    'recall_memories',
    'recent_files',
    'recipe_scale',
    'record_audio',
    'red_eye_fix',
    'reflex_game',
    'regex_test',
    'registry_read',
    'release_checklist',
    'release_checklist_report',
    'release_describe',
    'release_key',
    'release_record',
    'remember_person',
    'remember_promise',
    'remember_today',
    'remember_user_fact',
    'remote_control',
    'remove_object',
    'rent_split',
    'replace_in_file',
    'replay_programme',
    'reschedule_calendar_event',
    'research',
    'resize_image',
    'restore_backup',
    'restore_deleted_file',
    'restore_point_before_changes',
    'restore_window_layout',
    'resume_goal',
    'resume_task',
    'rhythm_subdivide',
    'riddle_time',
    'ring_my_phone',
    'rock_paper_scissors',
    'roll_dice',
    'roman_convert',
    'room_brightness',
    'room_noise_level',
    'rotate_image',
    'rotate_pdf',
    'rss_digest',
    'run_anticipation_routine',
    'run_command',
    'run_plan',
    'run_proactivity_bench',
    'run_routine',
    'run_workflow',
    'safe_eject_all',
    'sandbox_list',
    'sandbox_run',
    'save_email_draft',
    'save_routine',
    'save_snippet',
    'save_window_layout',
    'saved_wifi_networks',
    'savings_goal',
    'scale_notes',
    'scan_page',
    'scan_wifi_networks',
    'scheduled_agents',
    'score_intervention',
    'screen_break_plan',
    'screen_brightness_auto',
    'screen_diff',
    'screen_look',
    'screen_time_today',
    'screenshot_region',
    'screenshot_to_text_note',
    'scroll_until_found',
    'search_documents',
    'search_email',
    'search_file_contents',
    'search_indexed_files',
    'security_scan',
    'security_status',
    'semantic_search_knowledge',
    'semver_compare',
    'send_email',
    'sense_trends',
    'sentence_stats',
    'service_control',
    'service_schedule',
    'session_identity',
    'set_brightness',
    'set_default_printer',
    'set_discord_client_id',
    'set_distractions',
    'set_focus_assist',
    'set_microphone_mute',
    'set_process_priority',
    'set_refresh_rate',
    'set_reminder',
    'set_resolution',
    'set_screen_rotation',
    'set_screen_timeout',
    'set_startup_program',
    'set_timer',
    'set_volume_level',
    'set_wallpaper',
    'share_screen',
    'shopping_list',
    'shred_file',
    'signature_block',
    'silence_trim',
    'sim_predict_plan',
    'sim_predict_report',
    'site_permissions_review',
    'sleep_states',
    'slug_maker',
    'sniff_file',
    'sniff_link',
    'sniff_text',
    'snooze_alarm',
    'snooze_email',
    'social_balances',
    'social_debt_add',
    'social_debt_settle',
    'social_entry_delete',
    'social_gift_add',
    'social_nudge_check',
    'social_nudge_pause',
    'social_nudge_snooze',
    'social_occasion_add',
    'social_occasion_upcoming',
    'social_promise_add',
    'social_promise_complete',
    'social_promise_list',
    'social_send',
    'social_stay_in_touch',
    'solar_yield',
    'song_length_beats',
    'speak_text',
    'speaker_check',
    'speed_distance_time',
    'speed_test',
    'spelling_bee',
    'spice_substitute',
    'split_bill',
    'split_pdf',
    'ssl_cert_info',
    'stage_lighting',
    'stand_up_nudge',
    'stargazing_score',
    'start_companion',
    'start_focus',
    'start_meeting',
    'startup_impact',
    'startup_time_report',
    'status_strip',
    'step_goal_math',
    'stop_companion',
    'stop_meeting',
    'stop_sharing',
    'stopwatch',
    'story_chain',
    'story_dice',
    'story_outline',
    'straighten_photo',
    'strip_image_metadata',
    'study_exam_prep',
    'study_export_deck',
    'study_plan',
    'study_practice',
    'study_progress',
    'study_review',
    'study_session',
    'subscription_audit',
    'summarise_meeting_recording',
    'summarise_text',
    'summarise_youtube_video',
    'sunrise_sunset',
    'sync_folder',
    'sync_folders_two_way',
    'sync_updates',
    'system_event_log',
    'system_surface_action',
    'tab_census',
    'tail_file',
    'take_screenshot',
    'task_scheduler_control',
    'teach_list_sequences',
    'teach_record_sequence',
    'teach_replay_sequence',
    'technical_analysis',
    'tempo_terms',
    'text_diff',
    'text_stats',
    'tic_tac_toe',
    'tile_windows',
    'time_sync_status',
    'time_tracker',
    'timeline_recap',
    'timeline_recording',
    'timezone_convert',
    'timezone_meeting_planner',
    'tip_and_tax',
    'toggle_dark_mode',
    'top_processes',
    'trace_route',
    'train_custom_wake_word',
    'transcribe_audio',
    'translate_meeting',
    'translations',
    'travel_door_to_door',
    'travel_loadout',
    'travel_recipe',
    'travel_record',
    'travel_scene',
    'travel_scoreboard',
    'travel_sonify',
    'travel_spatial',
    'travel_transport',
    'travel_trip',
    'trip_countdown',
    'trivia_quiz',
    'trust_describe',
    'trust_record',
    'tuning_cents',
    'turn_timings',
    'two_way_sync_status',
    'type_clipboard',
    'type_text',
    'typing_test',
    'uia_click_control',
    'uia_find_control',
    'uia_read_tree',
    'uia_type_text',
    'undo_cannot_list',
    'undo_last_change',
    'undo_status',
    'uninstall_app',
    'unit_convert',
    'unsubscribe_finder',
    'update_plan_step',
    'update_restart_planner',
    'upload_youtube_video',
    'url_encode_decode',
    'use_toolbox',
    'uuid_generate',
    'uv_advice',
    'vcard_export',
    'vcard_import',
    'vehicle_routes',
    'video_captions',
    'video_cut_timeline',
    'video_probe',
    'video_silence_cut',
    'virtual_desktop',
    'vision_download',
    'vision_status',
    'vocab_word',
    'voice_agent',
    'voice_memos',
    'voice_note',
    'vpn_control',
    'wake_on_lan',
    'walk_time',
    'wallpaper_apply',
    'wallpaper_revert',
    'wallpaper_state',
    'wardrobe',
    'warehouse_stock',
    'warranty_log',
    'watch',
    'watch_gestures',
    'watcher_status',
    'watchlist',
    'water_break',
    'water_intake_math',
    'watermark_image',
    'wayback_lookup',
    'web_search',
    'webcam_snapshot',
    'website_status',
    'well_break_plan',
    'well_day_summary',
    'well_record_plan',
    'well_reminder',
    'well_winddown',
    'whats_pending',
    'wifi_dead_spot_map',
    'wifi_info',
    'window_always_on_top',
    'window_control',
    'window_opacity',
    'window_pin_toggle_all',
    'window_place',
    'window_snap',
    'windows_update_status',
    'winget_install',
    'winget_upgrade_all',
    'wishlist',
    'word_frequency',
    'word_game',
    'word_of_the_day',
    'workflow_build_plan',
    'workflow_distil',
    'workflow_runs',
    'workflow_to_playbook_steps',
    'world_clock',
    'wormhole_offer',
    'wormhole_receive',
    'wormhole_status',
    'write_clipboard',
    'write_file',
    'writing_prompt',
    'youtube_upload_status',
    'zip_control',
])

def _e(cap_id, phase, cap, state, tools=(), evidence=(), reason="",
       ref="", deadline="", owner="", question=""):
    """One inventory entry. States: WIRED / EXEMPT / KNOWN-GAP /
    UNVERIFIED (see the module docstring). `tools` are registry
    tool names the voice path runs through; `evidence` are
    "path:Name" static pins for behaviour-only capabilities."""
    return {"id": cap_id, "phase": phase, "cap": cap, "state": state,
            "tools": list(tools), "evidence": list(evidence),
            "reason": reason, "ref": ref, "deadline": deadline,
            "owner": owner, "question": question}


#: The audit's shorthand, used in refs below: AUDIT =
#: ~/workspace/VYUK-wiring-audit-2026-12-05.md (tree 1529704).
#: "audit gap N" = the consolidated gap list in AUDIT section (b).
CAPABILITIES = [
    # -- Phases 1-9 (build phases + game playing) --
    _e("p1-ask-screen", "1", "Ask about screen by voice", "WIRED",
       tools=["ask_screen"], ref="AUDIT (a) P1"),
    _e("p2-ask-files", "2", "Ask about indexed files by voice",
       "WIRED", tools=["ask_about_file"], ref="AUDIT (a) P2"),
    _e("p3-voice-registration", "3",
       "Voice registration of ask tools", "WIRED",
       tools=["ask_screen", "ask_about_file"], ref="AUDIT (a) P3"),
    _e("p4-meeting-qa", "4", "Mid-meeting Q&A by voice", "WIRED",
       tools=["meeting_question"],
       ref="AUDIT gap 1: core/meeting_live.py + core/meeting.py:412 (ask_live); "
           "only caller is typed hook gui/window_session_typed.py:449-463; zero "
           "hits in core/funnel/. Closed end to end on main (audit 4 part A, gap "
           "1): meeting_question -> ask_live, grounded in the live transcript. "
           "Flipped to WIRED (Wave 1, G-1)."),
    _e("p4-meeting-actions", "4", "Live action items by voice",
       "WIRED",
       tools=["meeting_question"],
       ref="AUDIT gap 2: same library; voice sees counts only via meeting_status "
           "(core/meeting.py:1146), no content. Closed end to end on main (audit "
           "4 part A, gap 2): no dedicated list-action-items tool, but the "
           "content is voice-reachable -- 'What are the action items so far?' is "
           "answered by meeting_question -> ask_live. Flipped to WIRED (Wave 1, "
           "G-1)."),
    _e("p5-notes-ingest", "5", "Notes-folder ingest by voice",
       "WIRED", tools=["use_my_notes"],
       evidence=["core/wave4e_voice_tools.py:use_my_notes",
                 "core/study_wiring.py:ingest_notes_folder"],
       ref="AUDIT gap 3: core/study_wiring.py:195,278,213; zero "
           "production callers. Plan row W-01; closed end to end "
           "in Wave 4e: use_my_notes (core/wave4e_voice_tools.py) "
           "ingests the notes folder through answer_study_turn / "
           "ingest_notes_folder, dispatch-proven by the gate; "
           "voice test tests/test_wave4e_voice.py TestStudyVoice."),
    _e("p5-study-qa", "5",
       "Grounded study Q&A/quiz/flashcards by voice", "WIRED",
       tools=["ask_my_notes", "quiz_me_on_notes",
              "make_flashcards_from_notes"],
       evidence=["core/wave4e_voice_tools.py:ask_my_notes",
                 "core/study_wiring.py:answer_study_turn"],
       ref="AUDIT gap 4: core/study_wiring.py:428,483,560,652,898; "
           "only caller typed hook :497-508; existing study tools "
           "don't call study_wiring. Plan row W-02; closed end to "
           "end in Wave 4e: ask_my_notes / quiz_me_on_notes / "
           "make_flashcards_from_notes (core/wave4e_voice_tools.py) "
           "run through answer_study_turn, grounded in the notes "
           "(quiz answers checked against the notes; the quiz "
           "branch saves its cards to the flashcard store so "
           "flashcard_answer can check them), dispatch-proven by "
           "the gate; voice test tests/test_wave4e_voice.py "
           "TestStudyVoice."),
    _e("p6-live-demo-capture", "6", "Live-demo capture by voice",
       "WIRED", tools=["teach_me", "stop_teaching"],
       evidence=["core/wave4e_voice_tools.py:teach_me",
                 "core/teach_observer.py:start_teach_session"],
       ref="AUDIT gap 5: core/teach_observer.py:420,968; only entry "
           "typed hook :884-904; teach_record_sequence explicitly "
           "disclaims it. Plan row W-03; closed end to end in Wave "
           "4e: teach_me / stop_teaching (core/wave4e_voice_tools.py) "
           "start and stop a teach session through "
           "start_teach_session / stop_teach_session, dispatch-proven "
           "by the gate; voice test tests/test_wave4e_voice.py "
           "TestTeachVoice."),
    _e("p6-replay-routine", "6", "Replay a taught routine by voice",
       "WIRED", tools=["teach_replay_sequence"],
       ref="AUDIT (a) P6"),
    _e("p7-enter-hands-free", "7", "Enter hands-free mode by voice",
       "WIRED", tools=["enter_hands_free"],
       evidence=["core/wave4e_voice_tools.py:enter_hands_free",
                 "core/hands_free.py:enter_mode"],
       ref="AUDIT gap 6: deliberately refused in code -- enter_mode "
           "requires source==\"gui-switch\" (core/hands_free.py:299-"
           "308); triage decides wire vs owner-decision. Owner "
           "decision D-04 (plan §4): allow voice arming WITH "
           "explicit spoken confirmation + audible announcement, "
           "never silent. Plan row W-04; closed end to end in Wave "
           "4e: enter_hands_free is T2 (confirm-gated) and arms "
           "only with source \"voice-confirmed\"; the armed line is "
           "announced, dispatch-proven by the gate; voice test "
           "tests/test_wave4e_voice.py TestHandsFreeVoice."),
    _e("p7-in-mode-loop", "7", "In-mode voice loop", "WIRED",
       evidence=["core/hands_free.py:try_live_hands_free_turn",
                 "core/hands_free.py:handle_spoken_turn"],
       ref="AUDIT gap 7: handle_spoken_turn "
           "(core/hands_free.py:596) has zero production callers. "
           "Plan row W-05; closed end to end in Wave 4e: "
           "try_live_hands_free_turn is called first in all three "
           "live voice clients (core/voice/cloud_text_turn.py, "
           "lite_client_session.py, local_client_mic.py) and "
           "consumes exit / repeat / confirm / unclear turns in "
           "mode, with the last answer persisted in the mode file "
           "so 'say that again' survives the stateless loop; "
           "voice test tests/test_wave4e_voice.py "
           "TestHandsFreeVoice."),
    _e("p8-phone-link-call", "8", "Phone Link call by voice",
       "WIRED",
       tools=["phone_link_call"],
       ref="AUDIT gap 8: core/phone_link.py; only callers typed hook (:651) + "
           "Contacts button; no *phone_link* registered anywhere in "
           "core/funnel/. Distinct from 14c (same library, earlier phase). "
           "Closed end to end on main (audit 4 part A, gap 8): phone_link_call "
           "registered in core/phone_link.py. Flipped to WIRED (Wave 1, G-1)."),
    _e("p8-phone-link-end-status", "8",
       "End call / call status by voice", "WIRED",
       tools=["phone_link_status"],
       evidence=["core/phone_link.py:phone_link_status_tool",
                 "core/phone_link.py:matches_phone_link_status"],
       ref="AUDIT gap 9: same library; typed hook only (:564) + "
           "core/morning_briefing.py:587. Closed end to end in Wave "
           "4a (W-06): phone_link_status registered in "
           "core/phone_link.py (handler phone_link_status_tool, "
           "matcher matches_phone_link_status), dispatch-proven by "
           "the gate; voice test tests/test_wave4a_voice.py "
           "PhoneLinkStatusTests ('Am I on a call?' -> 'Yes, with "
           "Mum, 12 minutes' / 'No call in progress.')."),
    _e("p8-contacts-call-button", "8",
       "Contacts Call button (voice entry)", "WIRED",
       tools=["phone_link_call"],
       ref="AUDIT gap 10: button exists (gui/window_pages_views.py:3902), no "
           "voice entry; plan did not designate it GUI-only. Closed end to end "
           "on main (audit 4 part A, gap 10): the button itself stays GUI-only "
           "(gui/window_pages_views.py:3902) -- the gap asked for a voice entry "
           "or an owner decision that it is GUI-only, and the underlying "
           "capability now has a voice entry via phone_link_call. Flipped to "
           "WIRED (Wave 1, G-1)."),
    _e("p9a-pixel-grid", "9a", "Pixel-grid reading by voice "
       "(via play_game)", "WIRED", tools=["play_game"],
       ref="AUDIT (a) P9a: library core/screen_qa.py, reached via "
           "registered play_game observe step -- no standalone tool, "
           "by plan design (section 4g)"),
    _e("p9a-window-move", "9a", "Window move/resize by voice",
       "WIRED", tools=["window_control"], ref="AUDIT (a) P9a"),
    _e("p9a-uipi-preflight", "9a", "UIPI pre-flight "
       "(via play_game)", "WIRED", tools=["play_game"],
       ref="AUDIT (a) P9a: helper core/desktop/control_system.py, "
           "called by play_game pre-flight; no standalone tool, by "
           "design"),
    _e("p9a-drag", "9a", "Drag by voice", "WIRED",
       tools=["drag_mouse"], ref="AUDIT (a) P9a"),
    _e("p9b-play-game", "9b", "play_game (start/stop/status)",
       "WIRED", tools=["play_game"], ref="AUDIT (a) P9b"),
    _e("p9b-live-chain", "9b", "live_chain() composition "
       "(via play_game)", "WIRED", tools=["play_game"],
       ref="AUDIT (a) P9b: core/brain/teach.py, invoked by the "
           "play_game session driver; not a tool, by design"),
    _e("p9b-stop-word", "9b", "Voice stop word / game status",
       "WIRED", tools=["play_game"],
       ref="AUDIT (a) P9b: via play_game actions stop/status"),
    _e("proof1-minesweeper", "9", "Proof 1 Minesweeper by voice",
       "WIRED", tools=["play_game"],
       ref="AUDIT (a) Proof 1: via play_game, profile "
           "minesweeper-classic"),
    _e("proof2-build-app", "9", "Proof 2 Build-an-app fix loop by "
       "voice", "WIRED", tools=["write_file", "run_command"],
       ref="AUDIT (a) Proof 2: via existing tools, by design"),
    _e("proof3-blender", "9", "Proof 3 Blender script-and-verify "
       "by voice", "WIRED", tools=["write_file", "run_command"],
       ref="AUDIT (a) Proof 3: same generic pair"),
    _e("proof4-2048", "9", "Proof 4 2048 by voice", "WIRED",
       tools=["play_game"],
       ref="AUDIT (a) Proof 4: via play_game, profile 2048-browser"),
    _e("proof5-solitaire", "9", "Proof 5 Solitaire by voice",
       "WIRED",
       tools=["play_game"],
       evidence=["core/skills_games.py:_default_solitaire_read",
                 "core/skills_games.py:_solitaire_points_for_board",
                 "core/vision_backend.py:describe_image"],
       ref="AUDIT gap 11 (Wave 4f, W-07, owner decision D-07): the "
           "production reader exists now — _default_solitaire_read "
           "captures the live Collection window, describe_image "
           "(Phase 17 seam) reads the cards as JSON, the board is "
           "validated by solitaire_parse_board, and the card screen "
           "points come from the window rect and the fixed Klondike "
           "layout (0-based piles, the chain's own key shape). Any "
           "unreadable card refuses the whole board. Voice proof: "
           "tests/test_wave4f_voice.py SolitaireReaderTests — the "
           "reader over the vision inject, and 'Play Solitaire' "
           "through the real funnel into a session whose first drag "
           "is aimed by the reader's own points. Field check still "
           "owed: real card art on real Windows (layout fractions "
           "and the VLM read are field-checked there).",
       owner="Wave 3 coordinator"),
    _e("proof6-run-my-day", "9", "Proof 6 \"Run my day\" by voice",
       "WIRED",
       tools=["run_day"],
       evidence=["core/wave4f_voice_tools.py:run_day"],
       ref="AUDIT gap 12 (Wave 4f, W-08): a SINGLE run_day tool, "
           "not a routine — the day's plan is composed live from "
           "the morning briefing, today's reminders, today's "
           "routines and the next calendar events, each leg run "
           "through the existing production function. A failed leg "
           "is recorded and the day continues (the "
           "test_day_in_the_life_proof leg pattern); the summary "
           "never claims a failed leg. Dispatch-proven by the "
           "gate; voice proof tests/test_wave4f_voice.py "
           "RunDayTests (incl. the failed-briefing leg).",
       owner="Wave 3 coordinator"),
    # -- Phase 10 (10a-10g) --
    _e("10a-ask-screen-uia", "10a", "Ask screen, UIA-first, OCR "
       "skipped", "WIRED", tools=["ask_screen"],
       ref="AUDIT (a) 10a"),
    _e("10a-describe-screen", "10a", "\"What's / describe my "
       "screen\"", "WIRED", tools=["ask_screen"],
       ref="AUDIT (a) 10a: same Q&A tools; no dedicated "
           "describe_screen tool, plan's proof uses the screen-Q&A "
           "path"),
    _e("10a-scroll-until-found", "10a", "Scroll-until-found, "
       "diff-first", "WIRED", tools=["scroll_until_found"],
       ref="AUDIT (a) 10a"),
    _e("10a-verify-after-click", "10a", "Verify-after-click reads "
       "predicted rect", "WIRED", tools=["click_anywhere"],
       ref="AUDIT (a) 10a"),
    _e("10a-game-turn-fast-read", "10a", "Game-turn fast read "
       "(<=1,000 ms/move)", "WIRED", tools=["play_game"],
       ref="AUDIT (a) 10a: 10a speeds the reads underneath"),
    _e("10b-remember-recall", "10b", "Remember/recall facts "
       "honestly (F1)", "WIRED",
       tools=["remember_user_fact", "recall_memories"],
       ref="AUDIT (a) 10b"),
    _e("10b-claims-honest", "10b", "Grocery/budget/warehouse claims "
       "honest", "WIRED", tools=["sync_folder", "warehouse_stock"],
       ref="AUDIT (a) 10b: registered tools; fixes in-handler"),
    _e("10b-generate-password", "10b", "Generate password, "
       "clipboard verified (F2)", "WIRED",
       tools=["generate_password"], ref="AUDIT (a) 10b"),
    _e("10b-mic-unmute-gated", "10b", "Mic unmute confirm-gated "
       "(F7)", "WIRED", tools=["mic_control"], ref="AUDIT (a) 10b"),
    _e("10b-screenshot-guard", "10b", "Screenshot capture-guard "
       "(F8)", "WIRED", tools=["take_screenshot"],
       ref="AUDIT (a) 10b: guard in-handler"),
    _e("10c-resume", "10c", "Resume interrupted task by voice",
       "WIRED", tools=["resume_task", "resume_goal",
                       "list_interrupted"],
       ref="AUDIT gap 13, wired by the Wave 3 load-bearing fix-up "
           "(2026-12-05): core/resume_tools.py registers the three "
           "tools on the existing ledger machinery "
           "(core/brain/task_ledger.py list_interrupted / "
           "list_interrupted_goals / rebuild_task / rebuild_goal; "
           "TurnCoordinator.resume_ledger_task; "
           "planner_rungoal.resume_goal with the T-5 prefix and a "
           "resolve-only picker over the re-gated steps). "
           "Voice-path tests in tests/test_load_bearing_wiring.py.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    _e("10d-input-attempt", "10d", "Unified input ladder "
       "(input_attempt)", "WIRED", tools=["input_attempt"],
       ref="AUDIT (a) 10d"),
    _e("10d-hold-key", "10d", "Key-hold (\"hold W to walk\")",
       "WIRED", tools=["hold_key", "release_key"],
       ref="AUDIT (a) 10d"),
    _e("10d-modifier-drag", "10d", "Modifier + drag", "WIRED",
       tools=["modifier_drag", "drag_mouse"], ref="AUDIT (a) 10d"),
    _e("10d-rung-memory", "10d", "Per-app rung memory (internal to "
       "ladder)", "WIRED",
       evidence=["core/desktop/input_ladder.py:RungMemory"],
       ref="AUDIT (a) 10d: internal to ladder, no separate tool "
           "promised"),
    _e("10e-teach-routine", "10e", "Teach a routine by voice",
       "WIRED", tools=["teach_record_sequence"],
       ref="AUDIT (a) 10e"),
    _e("10e-replay-routine", "10e", "Replay a routine by voice",
       "WIRED",
       tools=["teach_replay_sequence", "run_routine",
              "list_routines"],
       ref="AUDIT (a) 10e"),
    _e("10e-reworded-recall", "10e", "Reworded/paraphrase recall "
       "(\"Do my morning notes\")", "WIRED",
       evidence=["core/brain/planner_rungoal.py:run_goal", "core/memory/playbook_store.py:recall"],
       ref="AUDIT (a) 10e: inside the live goal path, not a separate tool "
           "(recall tiers, voice announcement). Re-pinned (Wave 1, item 1e(d)): "
           "the old pin named matched_tier, a function-body local; the behaviour "
           "lives in run_goal, with recall in the playbook store."),
    _e("10e-correction", "10e", "Mid-task correction captured + "
       "remembered", "WIRED",
       evidence=["core/brain/task_coordinator_tail.py:"
                 "check_mid_task_correction"],
       ref="AUDIT gap 14, wired by the Wave 3 load-bearing fix-up "
           "(2026-12-05): check_mid_task_correction in "
           "core/brain/task_coordinator_tail.py calls "
           "task_correction.handle_mid_task_utterance against the "
           "coordinator's live task (new live_task() accessor) and "
           "re-plans the remaining steps by verbatim substitution "
           "(persisted to the ledger at once); it is wired into "
           "handle_typed_turn and into the three mic-loop brain "
           "turns (cloud_text_turn, local_client_mic, "
           "lite_client_session) via the live-coordinator holder "
           "run_task notes/clears. Voice-path tests in "
           "tests/test_load_bearing_wiring.py.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    _e("10e-inspect-lessons", "10e", "Inspect learned workflows by "
       "voice", "WIRED", tools=["list_lessons"],
       ref="AUDIT gap 15, wired by the Wave 3 load-bearing fix-up "
           "(2026-12-05): core/lesson_tools.py registers "
           "list_lessons (T0, read) on PlaybookStore.list_lessons. "
           "Voice-path tests in tests/test_load_bearing_wiring.py.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    _e("10e-forget-lesson", "10e", "Forget a lesson by voice",
       "WIRED", tools=["forget_lesson"],
       ref="AUDIT gap 16, wired by the Wave 3 load-bearing fix-up "
           "(2026-12-05): core/lesson_tools.py registers "
           "forget_lesson (T2, confirm-gated) on "
           "PlaybookStore.forget_lesson. Voice-path tests in "
           "tests/test_load_bearing_wiring.py.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    _e("10e-semantic-search", "10e", "Semantic search + embedder "
       "provisioning by voice", "WIRED",
       tools=["semantic_search_knowledge", "search_documents",
              "embed_knowledge", "knowledge_embedding_status"],
       ref="AUDIT (a) 10e"),
    _e("10f-game-proof", "10f", "Game proof playtest by voice",
       "WIRED", tools=["play_game"],
       ref="AUDIT (a) 10f: driver runs turns through live_chain()"),
    _e("10f-non-game-chains", "10f", "Fusion / video / DAW / "
       "migration proof chains voice-invokable", "WIRED",
       tools=["run_proof_chain"],
       owner="Wave 3a wiring fix",
       ref="AUDIT (a) 10f; audit-2 gap 46 (still open); wiring fix "
           "plan W-35. Flipped to WIRED by Wave 3a (2026-12-06): "
           "run_proof_chain (core/proof_chain_tools.py) runs the "
           "four profiles in core/brain/proof_chains.py "
           "(CHAIN_PROFILES) through live_chain with the funnel "
           "executor — write_file / run_command / sync_folder / "
           "video_cut_timeline / generate_beat steps, verify reads "
           "re-reading each artifact from disk. The transcribe "
           "step of the video chain is W-80's (Wave 3d), not this "
           "row's. Voice path proved by "
           "tests/test_wiring_wave3a_proof_chains.py."),
    _e("10g-speed", "10g", "Faster turn / screen-read / startup "
       "(infrastructure)", "WIRED",
       evidence=["core/funnel/tools_registry_core.py:register_lazy"],
       ref="AUDIT (a) 10g: fixes in the app, not a new voice "
           "surface (commit 3568eca); applies to already-"
           "registered tools"),
    # -- Phase 11 (BYOK) --
    _e("11-switch-provider", "11", "Switch provider by voice with "
       "confirm", "WIRED", tools=["app_settings"],
       ref="AUDIT (a) Phase 11: handler routes live-voice set "
           "through settings_voice.route_voice_settings_request; "
           "cloud_provider branch in core/settings_voice.py. "
           "Caveat (not a fail): the app_settings description's "
           "enumerated setting list still names only theme/orb/"
           "voices/language/toggles -- cloud_provider is absent "
           "from the description text"),
    _e("11-fallback", "11", "Fallback to Gemini/local on missing/"
       "invalid/quota-out key", "KNOWN-GAP",
       deadline="triage after Wave 3",
       owner="Wave 3 coordinator",
       question="Where is the session-path fallback call? provider_can_serve is settings-only today.",
       evidence=["core/config.py:provider_can_serve"],
       ref="AUDIT (a) Phase 11: provider_can_serve (core/config.py:563) is "
           "called only from settings listing/validation "
           "(core/app_settings.py:349,372) and the gui_facade re-export -- never "
           "from a cloud session path (re-verified Wave 1, G-2). No session-path "
           "fallback call exists; this is a product gap feeding W-17 (smart "
           "routing)."),
    _e("11-key-entry", "11", "Key entry / key self-test by voice",
       "EXEMPT", reason="GUI-only",
       ref="phase11-plan.md section 6b/6c: 'No key is ever asked "
           "for by voice'; key test is a one-tap Advanced-card "
           "button"),
    # -- Phase 12 (real-time gap) --
    _e("12-reflex-entry", "12", "Reflex loop reacts in ms -- "
       "\"Play Dino\", loop arms, jumps, stop word halts it",
       "WIRED", tools=["reflex_game"],
       ref="AUDIT gap 17, wired by the Wave 3 load-bearing fix-up "
           "(2026-12-05): core/skills_games.py reflex_game (start / "
           "stop / status) — slow observe derives the ROI + trigger "
           "strip from the live screen, ReflexSession.start() runs "
           "the guard + pre-flight + capture warm-up, the engine "
           "runs on a worker thread, the stop word halts it within "
           "one iteration. Rule sets from core/desktop/reflex_loop.py "
           "factories (dino_rule_set / clicker_rule_set); no "
           "per-game module. Voice path proved by "
           "tests/test_load_bearing_wiring.py.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    # -- Phase 22 (real-time mastery, Wave 3, 2026-12-06) --
    _e("22-mastery", "22", "Real-time mastery: practise an opponent "
       "(watch-only, moveset table), review a round and rewrite "
       "the reflex rules between rounds, read the attempt ledger "
       "and the distribution report, show/forget moveset tables",
       "WIRED", tools=["mastery_practice", "mastery_review",
                       "mastery_ledger", "mastery_report",
                       "mastery_table"],
       ref="Phase 22 (2026-12-06): core/phase22_tools.py — the moveset table is "
           "a record type in the playbook store, the attempt ledger is the "
           "live_latency recorder extension, the review cycle is a live_chain "
           "turn, the distribution report is a summary() extension. Voice path "
           "proved by tests/test_phase22_mastery.py and "
           "tests/test_phase22_proof.py. Deadline 'before Wave 3 closes' met at "
           "the Phase 22 merge (2026-12-06) -- kept here as provenance (Wave 1 "
           "D9), not as work owed.",
       owner="Wave 3 Phase 22 builder"),
    _e("12-reflex-timing-report", "12", "Per-iteration latency "
       "ring p50/p95 + run report by voice", "WIRED",
       tools=["mastery_report"],
       ref="AUDIT gap 18: closed by Phase 22 (2026-12-06) — mastery_report "
           "surfaces the timing ring (p50/p95/p99 + worst + count-over per stage "
           "and reaction) and the fit table; mastery_ledger surfaces the "
           "per-tell attempt ledger. core/phase22_tools.py. Triage deadline "
           "'triage after Wave 3' removed (Wave 1 D9): the entry is WIRED, "
           "nothing is owed."),
    # -- Phase 13 (four proofs; plan promises no new tools) --
    _e("13-p1-research", "13", "P1 Deep research + write-up "
       "(citation ledger)", "WIRED",
       tools=["research_writeup"],
       owner="Wave 3a wiring fix",
       ref="AUDIT gap 19; wiring fix plan W-09. Flipped to WIRED "
           "by Wave 3a (2026-12-06): research_writeup "
           "(core/proof_chain_tools.py) runs the research "
           "live_chain profile in core/brain/proof_chains.py — "
           "ledger build (new_research_ledger / add_source / "
           "add_claim) -> validate_ledger -> write_file -> "
           "re-read verify, so [Sn] markers come from the ledger, "
           "never hand-typed. Voice path proved by "
           "tests/test_wiring_wave3a_proof_chains.py."),
    _e("13-p2-spreadsheet", "13", "P2 Real spreadsheet work "
       "(workbook write + verify)", "WIRED",
       tools=["write_spreadsheet"],
       owner="Wave 3a wiring fix",
       ref="AUDIT gap 20; wiring fix plan W-10. Flipped to WIRED "
           "by Wave 3a (2026-12-06): write_spreadsheet "
           "(core/proof_chain_tools.py) calls write_workbook / "
           "verify_workbook (core/brain/proof_chains.py) as a "
           "funnel tool — real .xlsx with formulas, verified by "
           "re-reading the file and by a real calc engine "
           "(LibreOffice headless recalc). Also fixed the model's "
           "closing-balance formula (=D last row, not SUM of the "
           "running-balance column — a real engine exposed the "
           "double-count). Voice path proved by "
           "tests/test_wiring_wave3a_proof_chains.py."),
    _e("13-p3-bugfix", "13", "P3 Fix a real bug (reproduce-first / "
       "minimality / neighbour gates)", "WIRED",
       tools=["fix_failing_test"],
       owner="Wave 3a wiring fix",
       ref="AUDIT gap 21; wiring fix plan W-11. Flipped to WIRED "
           "by Wave 3a (2026-12-06): fix_failing_test "
           "(core/proof_chain_tools.py) is the production caller "
           "for parse_test_failure / check_minimal_diff / "
           "compare_failure_sets (core/brain/proof_chains.py) — "
           "reproduce, verify_fix, and a chain action running the "
           "bugfix live_chain profile. Voice path proved by "
           "tests/test_wiring_wave3a_proof_chains.py."),
    _e("13-p4-booking", "13", "P4 Booking/shopping through payment "
       "(confirmation trail + chain money gates)", "WIRED",
       tools=["booking_trail"],
       owner="Wave 3a wiring fix",
       ref="AUDIT gap 22; wiring fix plan W-12. Flipped to WIRED "
           "by Wave 3a (2026-12-06): booking_trail "
           "(core/proof_chain_tools.py) is the production caller "
           "for new_booking_trail / record_confirm / amounts_agree "
           "/ render_booking_trail (core/brain/proof_chains.py). "
           "Payment stays the user's hands by design — the gap "
           "was the trail, not the purchase. Voice path proved by "
           "tests/test_wiring_wave3a_proof_chains.py."),
    # -- Phase 14 (everyday essentials) --
    _e("14a-email-read", "14a", "Email read", "WIRED",
       tools=["get_unread_email", "search_email",
              "get_email_triage", "snooze_email",
              "download_email_attachment"],
       ref="AUDIT (a) 14a"),
    _e("14a-email-reply", "14a", "Reply by voice (+ draft)",
       "WIRED", tools=["send_email", "save_email_draft"],
       ref="AUDIT (a) 14a"),
    _e("14a-casa-routed", "14a", "CASA route-D question",
       "UNVERIFIED", ref="AUDIT (a) 14a",
       question="Plan requires the route-D question asked in "
                "writing, answer recorded verbatim or marked "
                "still-owed with ticket/assessor named. Recorded "
                "only as owed (TOOLS_LOOPHOLES_AUDIT.md:353). Has "
                "the question been asked, and if so where is the "
                "ticket / assessor / answer recorded?"),
    _e("14b-whatsapp-send", "14b", "Real WhatsApp sending", "WIRED",
       tools=["social_send"], ref="AUDIT (a) 14b"),
    _e("14c-call-person", "14c", "Calling a real person "
       "(\"Call mum\")", "WIRED", tools=["phone_link_call"],
       ref="AUDIT gap 23, wired by the Wave 3 load-bearing "
           "fix-up (2026-12-05): phone_link_call registered in "
           "core/phone_link.py:register_all (T3, confirm-gated "
           "every time) over place_phone_link_call; live voice "
           "matcher try_live_phone_link_turn (same module) runs "
           "in the three mic-loop brain turns "
           "(core/voice/cloud_text_turn.py, "
           "core/voice/local_client_mic.py, "
           "core/voice/lite_client_session.py) after "
           "resolve_referent and before the backend — bare "
           "\"call mum\" matches only inside a voice turn "
           "(matches_phone_link_call voice=True), typed \"call "
           "mum\" still falls through to the model (SIP "
           "ambiguity preserved). Voice-path proof: "
           "tests/test_load_bearing_wiring.py "
           "TestPhoneLinkCallVoicePath.",
       deadline="before Phase 16 merges",
       owner="Wave 3 load-bearing fix-up"),
    _e("14d1-briefing", "14d", "On-demand briefing", "WIRED",
       tools=["get_morning_briefing"],
       ref="AUDIT (a) 14d-1: DAILY_JOB_SURFACES = (gmail, calendar, "
           "files, browser)"),
    _e("14d2-meeting-warnings", "14d", "Meeting warnings", "WIRED",
       evidence=["core/morning_briefing.py:check_meeting_warnings",
                 "gui/window_memory_routines.py:"
                 "_check_meeting_warnings"],
       ref="AUDIT (a) 14d-2: live QTimer (60 s beat) -> "
           "_check_meeting_warnings -> check_meeting_warnings"),
    _e("14d3-proactive-fire", "14d", "Proactive morning fire "
       "(speak at 07:30 when present)", "WIRED",
       evidence=["core/morning_briefing.py:fire_morning_briefing",
                 "gui/window_memory_routines.py:_check_briefing"],
       ref="AUDIT (a) 14d-3; narrowed by audit 4 part F §C -- quiet hours absent "
           "from the live path (W-95). Wave 4b wiring fix (2026-12-06): the live "
           "path moved onto fire_morning_briefing — gui/window_memory_routines.py "
           "_check_briefing now calls it with the window's seams (digest build, "
           "speak half, idle probe, _in_call), so the live fire consults quiet "
           "hours (notify_allowed), the spam ceiling, and the claim-then-speak "
           "once/day rule, and stores the briefing whenever it withholds one. "
           "Voice-path tests in tests/test_wave4b_voice.py (quiet morning stays "
           "silent and stored; normal morning fires once, presence-gated, never "
           "on a call). D-A66 (presence gate needs idle-probe True) is unchanged "
           "by this move — the probe is the same one — and stays a field-check "
           "question, not a wiring fix."),
    _e("14e-continuous", "14e", "Continuous conversation "
       "(barge-in, no wake word per turn)", "WIRED",
       evidence=["core/brain/turn_machine_state.py:machine_for",
                 "core/brain/turn_machine_state.py:gate_for"],
       ref="AUDIT (a) 14e: turn machine wired into the live mic "
           "loop, not as a tool (correct shape). Caveats (not "
           "wiring gaps): barge-in veto never fires at the default "
           "machine base (D-A57); compaction dormant while the gate "
           "is off (D-A59). Field check still owed"),
    _e("14f-undo", "14f", "Undo (\"Undo that\")", "WIRED",
       tools=["undo_last_change", "undo_status", "undo_cannot_list"],
       evidence=["core/resilience/resilience_gate.py:configure_undo",
                 "core/undo_producers_p1.py:ensure_producers_registered"],
       ref="AUDIT gap 24: tools ARE registered "
           "(undo_last_change/undo_status/undo_cannot_list) and the "
           "funnel undo hook IS live in dispatch -- but the shared "
           "undo store was configured only on first Doctor-page "
           "visit. Wave 4b wiring fix (2026-12-06, W-13): main.py "
           "configures the store at startup (data/undo_w3.json, the "
           "same path the Doctor page configures — idempotent) and "
           "registers the restorers there too (undo_producers_p1 + "
           "undo_completion), so a voice-only session that never "
           "opens Doctor still gets 'Undo that'. Voice-path tests "
           "in tests/test_wave4b_voice.py (write_file by voice, then "
           "undo_last_change restores it)."),
    # -- Phase 15 (audited on branch wave3-phase15-five, snapshot
    #    fa420b1; merged into build-code-gaps via the Phase 15
    #    fix-up head 473ee9f -- 15.1/15.2/15.3/15.4-find flipped to
    #    WIRED below; 15.5 boot wired but its voice entry is
    #    owner-parked (see that entry); tier2-captions and
    #    delete-photo-index still KNOWN-GAP) --
    _e("15.1-away-jobs", "15.1", "Create away job by voice, run, "
       "report spoken + saved", "WIRED", tools=["scheduled_agents"],
       ref="AUDIT (a) 15.1 + Phase 15 fix-up head 473ee9f: "
           "create_away_job/away_report are actions on the "
           "existing scheduled_agents tool; voice-path tests in "
           "tests/test_phase15_away.py. Caveat carried: "
           "away_resume_gate has no production caller -- only "
           "tests and a comment; not consulted inside _run_away_job"),
    _e("15.1-missed-job", "15.1", "Job scheduled 03:00, PC off, "
       "next start reports missed + run-late-or-skip", "WIRED",
       tools=["scheduled_agents"],
       evidence=["core/scheduled_agents.py:_missed_action"],
       ref="AUDIT (a) 15.1 Proof D (branch snapshot); audit-2 gap 47 (still "
           "open). Wave 4b wiring fix (2026-12-06, W-36): the scheduled_agents "
           "tool gains a free-read 'missed' action — it reads the engine's "
           "persisted missed log, builds each missed job's report with "
           "away_missed_report (steps from the surviving manifest), saves it "
           "into the away-reports store, and speaks it via away_report_speech "
           "(which carries the run-late-or-skip offer). Voice-path tests in "
           "tests/test_wave4b_voice.py ('What did I miss?' -> the missed-job "
           "report, spoken — not raw rows)."),
    _e("15.2-fix-pc", "15.2", "\"WiFi isn't working\" / crashing "
       "app / disk full / admin-only human step / came-back "
       "diagnose-only", "WIRED", tools=["fix_pc"],
       ref="AUDIT (a) 15.2 + Phase 15 fix-up head 473ee9f: tool "
           "fix_pc (core/pc_fixer.py) registered, confirm-gated; "
           "voice-path tests in tests/test_phase15_pcfixer.py."),
    _e("15.3-summaries", "15.3", "Meeting-recording / YouTube "
       "summaries by voice (incl. honest no-captions refusal, "
       "offline extractive path)", "WIRED",
       tools=["summarise_meeting_recording",
              "summarise_youtube_video"],
       ref="AUDIT (a) 15.3 + Phase 15 fix-up head 473ee9f: both "
           "tools registered; voice-path tests in "
           "tests/test_phase15_summary.py."),
    _e("15.4-find", "15.4", "Find photo / invoice by voice "
       "(\"photo from dad's birthday\", \"invoice from last March\")",
       "WIRED", tools=["ask_about_file", "index_photos"],
       ref="AUDIT (a) 15.4 + Phase 15 fix-up head 473ee9f: photo-evidence legs "
           "landed in core/file_qa.py; index_photos registered as a funnel tool "
           "(audit-2 gap 48 closed here -- a voice way to build the index now "
           "exists, not just search a pre-built one). Voice-path tests in "
           "tests/test_phase15_find.py (incl. TestVoiceIndexPhotos)."),
    _e("15.4-tier2-captions", "15.4", "Tier 2: find photo by "
       "caption word (\"cake\")", "WIRED",
       tools=["caption_photos", "find_photo_by_caption"],
       evidence=["core/disk_index.py:caption_photos",
                 "core/disk_index.py:search_photos_by_caption",
                 "core/wave4f_voice_tools.py:caption_photos"],
       ref="AUDIT gap 38 (Wave 4f, W-28): the captioner fills "
           "photo_captions through the Phase 17 vision seam "
           "(core/disk_index.py:caption_photos — local, nothing "
           "uploaded; unchanged files re-marked done by SHA-256, "
           "failures stay pending, never guessed) and "
           "find_photo_by_caption searches it. Dispatch-proven by "
           "the gate; voice proof tests/test_wave4f_voice.py "
           "PhotoCaptionTests (index -> caption -> 'find the photo "
           "with cake').",
       owner="Wave 3 coordinator"),
    _e("15.4-delete-photo-index", "15.4", "Delete photo index "
       "whole on voice confirm", "WIRED",
       tools=["forget_photos"],
       evidence=["core/file_qa.py:forget_photos",
                 "core/wave4f_voice_tools.py:forget_photos"],
       ref="AUDIT gap 39 (Wave 4f, W-29): forget_photos is a "
           "confirm-gated funnel tool now (T2, the funnel's "
           "confirm gate asks first; the handler runs the "
           "confirmed drop). Dispatch-proven by the gate; voice "
           "proof tests/test_wave4f_voice.py PhotoCaptionTests "
           "('Forget my photos' -> 'Forgot the photo index' and a "
           "re-search finds nothing).",
       owner="Wave 3 coordinator"),
    _e("15.5-second-person", "15.5", "Second person in the house "
       "(enrol, separation, switch discipline, sharing, removal)",
       "WIRED",
       tools=["add_second_person", "switch_profile",
              "who_is_listening", "share_with_second_person",
              "stop_sharing_with_second_person",
              "list_shared_with_second_person",
              "remove_second_person", "list_profile_audit"],
       evidence=["core/profiles.py:create_profile",
                 "core/profiles.py:check_cross_boundary",
                 "core/profiles.py:switch_profile",
                 "core/profiles.py:grant_share",
                 "core/profiles.py:remove_profile"],
       ref="AUDIT gaps 40-44 + Phase 15 fix-up head 473ee9f (boot "
           "wiring) + Wave 3b wiring fix (W-30--W-34, 2026-12-06): "
           "register_all in core/profiles.py registers the eight "
           "tools above; separation is enforced in production "
           "(calendar/files/photo paths consult "
           "guard_person_read/check_cross_boundary, the send path "
           "consults check_action_allowed incl. the R15-5 "
           "re-auth rule); the 3-wrong-PIN lock and the "
           "switch-then-instruct refusal are enforced by the "
           "switch_profile funnel tool; sharing indexes into / "
           "drops from the guest index at grant/revoke. "
           "Voice-path tests in tests/test_wave3b_profiles_voice.py "
           "(19 tests, all through tools.execute()). Field check "
           "by voice alone on real Windows still owed.",
       owner="Wave 3b builder"),
    # -- Phase 18 (trust & safety) --
    _e("18-1-privacy-ledger", "18§1", "Privacy ledger (\"What left "
       "my machine?\")", "WIRED", tools=["get_activity_log"],
       ref="AUDIT (a) 18 section 1"),
    _e("18-2-provenance", "18§2", "Provenance rule (observed "
       "content is DATA)", "WIRED",
       evidence=["core/speech_guard.py:guard_spoken_text"],
       ref="AUDIT (a) 18 section 2: behaviour on the live path "
           "(guard_spoken_text in live speech paths, planner "
           "screen, voice-confirm gate). No tool promised; the "
           "turn itself is the path"),
    _e("18-3-risk-ladder", "18§3", "Risk ladder", "WIRED",
       evidence=["core/funnel/tool_classification.py:classify_call"],
       ref="AUDIT (a) 18 section 3: behaviour in the funnel (tier "
           "table + confirm summaries scaling with tier + hearing "
           "flag in the live turn path). Every voice tool call "
           "passes through it"),
    _e("18-4a-cap-enforce", "18§4a", "Spend-cap enforcement (hard "
       "stop)", "WIRED",
       evidence=["core/voice/cloud_text_helpers.py:"
                 "_cost_preflight_or_raise"],
       ref="AUDIT (a) 18 section 4a: cap preflight runs on every "
           "billable cloud turn; cap refusal records a spend-cap "
           "chain entry"),
    _e("18-4a-set-cap", "18§4a", "Set cap by voice (\"Set my OpenAI "
       "cap to ten dollars\")", "WIRED", tools=["app_settings"],
       evidence=["core/app_settings.py:_CAP_PROVIDERS",
                 "core/app_settings.py:parse_dollars",
                 "core/settings_voice.py:_validate_value"],
       ref="AUDIT gap 25, wired by Wave 3c (2026-12-06): one cap "
           "key per BYOK provider on the app_settings allowlist "
           "(groq/openai/claude/xai/mistral/deepseek_cap, "
           "core/app_settings.py) — the write is the config field "
           "+ .env, the same two stores the Advanced GUI writes, "
           "read back through _confirm_set; the voice propose path "
           "validates dollar amounts (digits or words) in "
           "settings_voice. Voice proof: tests/"
           "test_phase18_voice_wave3c.py TestSetCapByVoice"),
    _e("18-4a-meter", "18§4a", "Meter read-back by voice",
       "WIRED", tools=["get_spend_meter"],
       evidence=["core/phase18_voice_tools.py:get_spend_meter",
                 "core/voice/cloud_text_helpers.py:byok_spend_meter"],
       ref="AUDIT gap 26, wired by Wave 3c (2026-12-06): the "
           "get_spend_meter voice tool reads byok_spend_meter and "
           "speaks spend + cap remaining (or honestly reports "
           "spend unknown, never zero). Merged with 11-spend-meter "
           "(Wave 1 G-1): same surface, one entry, one state. "
           "Voice proof: tests/test_phase18_voice_wave3c.py "
           "TestSpendMeterByVoice"),
    _e("18-4b-smart-routing", "18§4b", "Smart routing (cheap vs "
       "strong, choice shown)", "WIRED",
       evidence=["core/voice/cloud_text_helpers.py:"
                 "routed_model_for_turn",
                 "core/voice/cloud_text_turn.py:_brain_turn",
                 "core/voice/cloud_text_turn.py:_chat_completion"],
       ref="AUDIT gap 27, wired by Wave 3c (2026-12-06): the real "
           "session seam is GroqSessionTurnMixin._brain_turn / "
           "_chat_completion (core/voice/cloud_text_turn.py) — "
           "_brain_turn picks the model once per turn through "
           "routed_model_for_turn() (difficulty from the "
           "planner's own classification via routing_difficulty, "
           "fast/strong pair from the provider table), "
           "_chat_completion honours the pick, and the reply "
           "carries the D-ROUTE-3 choice line, spoken. The build "
           "record's claim did not hold before this fix (audit 4 "
           "found zero callers of route_choice in core/); it holds "
           "now, through routed_model_for_turn -> route_choice. "
           "Scope: the cloud-text (BYOK) session only — Gemini "
           "Live keeps its configured model. The failed_on_fast "
           "escalation input exists on route_choice but the "
           "session does not retry a failed fast call, so no live "
           "escalation is wired. Voice proof: tests/"
           "test_phase18_voice_wave3c.py TestSmartRouting. "
           "Does NOT resolve the 11-fallback G-2 question (the "
           "session-path fallback call) — routing is not "
           "fallback; that entry stays KNOWN-GAP."),
    _e("18-4c-key-hygiene", "18§4c", "Key hygiene (one path, "
       "keyring only, endpoint allowlist)", "WIRED",
       evidence=["core/google_services_token.py:"
                 "_token_keyring_username"],
       ref="AUDIT (a) 18 section 4c: behaviour in the live request "
           "path (keyring-first token store, key-endpoint "
           "allowlist)"),
    _e("18-4c-key-test", "18§4c", "Key test by voice (\"Test my "
       "OpenAI key\")", "WIRED", tools=["test_provider_key"],
       evidence=["core/phase18_voice_tools.py:test_provider_key_voice",
                 "core/voice/cloud_text_helpers.py:test_provider_key"],
       ref="AUDIT gap 28, wired by Wave 3c (2026-12-06): the "
           "test_provider_key voice tool calls test_provider_key "
           "and speaks its plain-language sentence (\"Key works\" "
           "/ \"Key fails: <plain-language reason>\"); the key "
           "is resolved inside the helper, never taken as an "
           "argument, never logged. Voice proof: tests/"
           "test_phase18_voice_wave3c.py TestKeyTestByVoice"),
    _e("18-4c-key-delete", "18§4c/§4d", "Key delete by voice "
       "(\"Delete my OpenAI key\")", "WIRED",
       tools=["delete_api_key"],
       evidence=["core/phase18_voice_tools.py:delete_provider_key",
                 "core/config.py:delete_api_key"],
       ref="AUDIT gap 29, wired by Wave 3c (2026-12-06), owner "
           "decision D-19 (APPROVE key-delete tool, +1 tool, T3). "
           "The delete_api_key voice tool (T3, confirm-gated) "
           "calls delete_api_key and speaks its verified sentence "
           "(\"Deleted — verified gone\"); the verified delete "
           "is the five-step keyring + env + singleton + .env + "
           "scan, and the table now covers all six BYOK providers "
           "(core/config.py: _API_KEY_PROVIDERS). Voice proof: "
           "tests/test_phase18_voice_wave3c.py "
           "TestKeyDeleteByVoice"),
    _e("18-4d-deletion", "18§4d+§5d", "Verified deletion / token "
       "hygiene (mechanism)", "WIRED",
       evidence=["core/audit.py:scan_logs_for_secrets"],
       ref="AUDIT (a) 18 section 4d/5d: verified five-step delete "
           "(core/google_services_token.py, core/gemini_oauth.py), "
           "keyring store + migration, self-scan, Doctor "
           "token-store lines. GUI Disconnect button calls "
           "google_signin.disconnect_all()"),
    _e("18-4d-disconnect", "18§4d/§5d", "Voice \"Disconnect Google\"",
       "WIRED", tools=["disconnect_google"],
       evidence=["core/phase18_voice_tools.py:disconnect_google",
                 "core/google_signin.py:disconnect_all"],
       ref="AUDIT gap 30, wired by Wave 3c (2026-12-06): the "
           "disconnect_google voice tool (T3, confirm-gated) "
           "calls signin.disconnect_all(), the same call the GUI "
           "button at gui/window_brain_services.py:895 makes — "
           "revokes and verified-deletes BOTH token files "
           "(Gemini + Google services) — and speaks "
           "\"Disconnected. \" + the verified per-token "
           "sentences. Voice proof: tests/"
           "test_phase18_voice_wave3c.py "
           "TestDisconnectGoogleByVoice"),
    _e("18-4e-provider-errors", "18§4e", "Provider errors "
       "(plain-language + self-test verdict spoken)", "WIRED",
       evidence=["core/voice/cloud_text_helpers.py:"
                 "translate_provider_error"],
       ref="AUDIT (a) 18 section 4e: translate_provider_error "
           "called in the live turn path. The spoken verdict is "
           "the self-test's sentence; the test trigger by voice "
           "is the GAP row 18-4c-key-test above"),
    _e("18-4f-privacy-screen", "18§4f", "Provider-privacy screen "
       "(\"compare the providers\")", "WIRED",
       tools=["compare_providers"],
       evidence=["core/phase18_voice_tools.py:compare_providers",
                 "core/privacy_copy.py:provider_privacy_rows"],
       ref="AUDIT gap 31, wired by Wave 3c (2026-12-06), shape "
           "TOOL-ONLY (builder call): the compare_providers "
           "voice tool reads provider_privacy_rows and speaks the "
           "comparison — the privacy rows, not marketing copy — "
           "with every row in full in the tool result, so a "
           "Settings render can reuse it later. No Settings Qt "
           "render was added: the gap's proof is the voice read, "
           "and GUI work is unverifiable on Linux. Voice proof: "
           "tests/test_phase18_voice_wave3c.py "
           "TestProviderPrivacyByVoice"),
    _e("18-5a-checklist", "18§5a", "Verification as a finite "
       "checklist", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 18 section 5a: docs/google-verification/"
           "console-checklist.md exists (project vyuk-515320); "
           "COMMERCIAL_PHASE0.md carries the verification record"),
    _e("18-5b-oauth-fallback", "18§5b", "Single OAuth client SPOF "
       "(tiered fallback)", "WIRED",
       evidence=["core/brain/brain_session_core.py:"
                 "quota_fallback_message"],
       ref="AUDIT (a) 18 section 5b: behaviour in the live "
           "session (tiered fallback, mid-session quota fallback)"),
    _e("18-5c-quota-protocol", "18§5c", "Quota attribution "
       "protocol", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 18 section 5c: design-only per plan (\"do not "
           "run it\"); protocol recorded in COMMERCIAL_PHASE0.md "
           "(commit eec8a5a)"),
    _e("18-5e-no-account-recovery", "18§5e", "No-account recovery "
       "(\"your data is a folder\")", "WIRED", tools=["my_data"],
       ref="AUDIT (a) 18 section 5e: export/import actions, T2 "
           "confirm-gated"),
    _e("18-6a-installer-onboarding", "18§6a", "Slim installer + "
       "4-step onboarding + guided first task", "EXEMPT",
       reason="doc-only",
       ref="AUDIT (a) 18 section 6a: GUI/product flow by the "
           "plan's own design. Verified present: FIRST_RUN_STAGES "
           "is 4 stages (gui/firstrun_g.py:178); guided first task "
           "sends via _send_home_command. Slim installer rebuild "
           "itself was owner-deferred"),
    _e("18-6b-diagnostics", "18§6b", "Diagnostics (\"Send "
       "diagnostics\") + update safety", "WIRED",
       tools=["diagnostics_preview"],
       ref="AUDIT (a) 18 section 6b: 'Send diagnostics' button "
           "live on Doctor page; diagnostics_preview is a "
           "redacted-first preview (no send in the tool by "
           "design). Rollback mechanism pre-existed"),
    _e("18-6b-crash-dialog", "18§6b", "I1 crash dialog (\"VYUK "
       "crashed last time...\")", "WIRED",
       tools=["report_last_crash"],
       evidence=["core/wave4e_voice_tools.py:report_last_crash",
                 "core/crash_dialog.py:crash_dialog_text",
                 "gui/crash_dialog.py:build_crash_dialog"],
       ref="AUDIT gap 32: no dialog exists anywhere. Build record: "
           "\"assessed, NOT wired (recorded as owed)\" -- needs an "
           "owner decision on whether a startup dialog appears at "
           "all. Owner decision D-22 (plan §4): build the crash "
           "dialog (what it says, what it offers). Plan row W-22; "
           "closed end to end in Wave 4e: crash signatures were "
           "already recorded (core/feedback_report.py); the dialog "
           "is new (core/crash_dialog.py + gui/crash_dialog.py), "
           "shown at startup after onboarding "
           "(gui/window_memory_activity.py:_run_startup_crash_check), "
           "spoken aloud, with a Send-the-report offer that reuses "
           "the Trust-page export; report_last_crash reads it by "
           "voice, dispatch-proven by the gate; voice test "
           "tests/test_wave4e_voice.py TestCrashVoice."),
    _e("18-6c-measure-machine", "18§6c", "Measure the machine, fit "
       "the app", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 18 section 6c: GUI display by plan design. "
           "Verified present: machine profile measured at "
           "onboarding (gui/onboarding.py:479) and shown in the "
           "Doctor hero"),
    # -- Phase 19 (survival / docs / file flow) --
    _e("19-1-bus-factor", "19-1", "Maintainer bottleneck (bus "
       "factor)", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 19-1: CONTRIBUTING.md, SURVIVABILITY.md, "
           "docs/CODE_HEALTH.md, ARCHITECTURE.md -- all exist at "
           "plan-named paths, committed in e331b8d. Plan section "
           "1e: voice proof does not apply"),
    _e("19-2-variety-matrix", "19-2", "Real-world variety matrix",
       "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 19-2: docs/FIELD_CHECK_MATRIX.md exists at "
           "the plan-named path, committed in e331b8d"),
    _e("19-3-voice-setup", "19-3", "Voice-first setup (no-mouse "
       "onboarding)", "WIRED",
       evidence=["core/setup_voice.py:first_launch_voice_setup",
                 "core/setup_voice.py:VoiceSetupDriver",
                 "gui/window_shell_onboarding.py:start_voice_setup"],
       ref="AUDIT gap 33: core/setup_voice.py (spoken_form, "
           "parse_setup_answer, next_stage, resume_stage) has zero "
           "production callers -- no import from "
           "gui/onboarding_flow.py, gui/onboarding.py, "
           "gui/firstrun_g.py, or anywhere in core/ or gui/. Stage "
           "machine exists, but the spoken-form layer that would "
           "drive it by voice is library + tests only. Plan row "
           "W-23; closed end to end in Wave 4e, reusing Wave 4c's "
           "seam (W-74: --voice-setup flag, VoiceSetupDriver): the "
           "first-launch path now invokes the driver through "
           "first_launch_voice_setup (fresh install -> voice; a "
           "begun first run resumes at the first open stage), "
           "voice test tests/test_wave4e_voice.py "
           "TestFirstLaunchVoiceSetup. Behaviour-only capability: "
           "no funnel tool, evidence pins only; the real-install "
           "check is a field-check item."),
    _e("19-4-disclosure", "19-4", "AI disclosure (every call/"
       "message)", "WIRED",
       evidence=["core/privacy_copy.py:AI_DISCLOSURE_VOICE_FMT"],
       ref="AUDIT (a) 19-4: behaviour enforced at the live seams (SIP agent "
           "say-point, message prepare/verify, Phone Link confirm dialog + log "
           "field). One constant. Caveat: the Phone Link proof rides 14c's voice "
           "path, itself WIRED"),
    _e("19-5-guardrails", "19-5", "Abuse guardrails", "WIRED",
       evidence=["core/abuse_guard.py:check_outbound",
                 "core/abuse_guard.py:check_impersonation"],
       ref="AUDIT (a) 19-5: behaviour in the live send/call paths; "
           "counters restart-surviving"),
    _e("19-6-coach", "19-6", "Discoverability coach (\"What can I "
       "say?\")", "WIRED", tools=["what_can_i_say"],
       evidence=["core/wave4e_voice_tools.py:what_can_i_say",
                 "core/coach.py:suggest"],
       ref="AUDIT gap 34: core/coach.py (suggest, "
           "speak_suggestions, answer_how_do_i, follow_on, 30 "
           "curated tasks) has zero production callers and no "
           "funnel tool. Plan section 6c D1 requires \"What can I "
           "say?\" / \"How do I...?\" as first-class voice commands "
           "-- no voice route exists. Plan row W-24; closed end to "
           "end in Wave 4e: what_can_i_say (core/wave4e_voice_tools.py) "
           "answers from the real tool list (live registry count) "
           "and routes 'how do I X' through answer_how_do_i, "
           "dispatch-proven by the gate; voice test "
           "tests/test_wave4e_voice.py TestCoachVoice."),
    _e("19-7-feedback-voice", "19-7", "Feedback loop -- voice "
       "entry (\"Report a problem\" / \"That was wrong\" / \"I have "
       "an idea\")", "WIRED", tools=["give_feedback"],
       evidence=["core/wave4e_voice_tools.py:give_feedback",
                 "core/feedback_report.py:record_pending_report"],
       ref="AUDIT gap 35: no voice route. feedback_report.py called only from "
           "GUI (gui/window_trust.py:539, gui/doctor_page.py:1996). \"That was "
           "wrong\" classifies as a mid-task correction "
           "(core/brain/task_correction.py:80) -- which is WIRED (see "
           "10e-correction). Plan row W-25; closed end to end in Wave "
           "4e: give_feedback (core/wave4e_voice_tools.py) builds the "
           "report (problem / idea / wrong) through the feedback_report "
           "builders and files it as pending via record_pending_report "
           "(born unapproved; filing is not sending), dispatch-proven "
           "by the gate; voice test tests/test_wave4e_voice.py "
           "TestFeedbackVoice."),
    _e("19-7-feedback-docs", "19-7", "Feedback loop -- owner-side "
       "intake docs", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 19-7: docs/FEEDBACK_TRIAGE.md + .github/"
           "ISSUE_TEMPLATE/feedback.md exist at plan-named paths, "
           "committed in e331b8d"),
    _e("19-8-legal", "19-8", "Legal (DPDP + GDPR, liability, "
       "policy vs reality)", "EXEMPT", reason="doc-only",
       ref="AUDIT (a) 19-8: docs/LEGAL_GAPS.md exists at the "
           "plan-named path, committed in e331b8d. Plan section "
           "8e: voice proof does not apply"),
    _e("19-9-rollout", "19-9", "Staged rollout + pull-back",
       "WIRED",
       evidence=["core/health/updater_policy.py:rollout_eligible"],
       ref="AUDIT (a) 19-9: behaviour in the live update path "
           "(eligibility enforced in core/health/updater_check.py:"
           "88-113 via updater_policy -- cohorts, rollout_pct, "
           "revoked_versions, install-id hash); feed contract in "
           "docs/update-feed/README.md"),
    _e("19-9-early-optin", "19-9", "Early opt-in by voice (\"Join "
       "the early updates\")", "WIRED", tools=["join_early_updates"],
       evidence=["core/wave4e_voice_tools.py:join_early_updates",
                 "core/health/updater_policy.py:set_cohort_opt_in"],
       ref="AUDIT gap 36: set_cohort_opt_in "
           "(core/health/updater_policy.py:72) has zero callers in "
           "core/ or gui/ -- not even a GUI switch. No funnel tool. "
           "Plan row W-26; closed end to end in Wave 4e: "
           "join_early_updates is T2 (confirm-gated) and opts the "
           "install into / out of the early cohort through "
           "set_cohort_opt_in, claimed only after a re-read of the "
           "cohorts file, dispatch-proven by the gate; voice test "
           "tests/test_wave4e_voice.py TestEarlyUpdatesVoice."),
    _e("19-10-privacy-flip", "19-10", "Privacy flip (denylist -> "
       "allowlist)", "WIRED",
       evidence=["core/capture_guard.py:purpose_allows"],
       ref="AUDIT (a) 19-10: behaviour in the guard every capture "
           "passes through (two-ring guard in core/capture_guard.py)"),
    _e("ng2-one-task-exception", "19-10", "One-task capture "
       "exception grant by voice (\"read it this once\")", "WIRED",
       tools=["screen_look", "take_screenshot", "ask_screen",
              "ocr_screen"],
       evidence=["core/capture_guard.py:request_one_task_exception",
                 "core/capture_guard.py:denylisted_foreground_scope",
                 "core/desktop/vision_manager.py:capture_native_image",
                 "core/funnel/tools_handlers_capture_launch.py:"
                 "_asking_screen_capture"],
       ref="Audit 5 NG-2 (audit5-part2-w33-w66.md §3): "
           "grant_one_task_exception had zero production callers, "
           "so a one-time allow for a denylisted capture could "
           "never be exercised. Closed end to end: the voice "
           "screen-read path asks once through confirm_gate "
           "(capture_guard.request_one_task_exception, explicit "
           "yes only) and retries the read once, consuming the "
           "grant in the same stack (VisionManager."
           "capture_native_image, allow_one_task_ask=True, passed "
           "by screen_look / take_screenshot / ask_screen via "
           "_asking_screen_capture / the OCR first attempt). The "
           "Aadhaar/OTP refusal set stays purpose-blind — "
           "evidence_span_decision checks content before the "
           "exception can allow, and a grant spent on a refused "
           "content read does not linger. Voice test "
           "tests/test_ng2_one_task_exception.py (16 tests: "
           "guard + capture + funnel voice loop)."),
    _e("19-11-intake", "19-11", "File intake (drag-drop / Send-to "
       "/ phone upload + spoken acknowledgement)", "WIRED",
       evidence=["gui/window_shell_frame.py:_accept_handed_files"],
       ref="AUDIT (a) 19-11: live GUI/companion paths (gesture by "
           "the plan's own design, section 11h)"),
    _e("19-11-handed-files-voice", "19-11", "Voice use of handed "
       "files (\"Summarise this\" / \"forget that file\")",
       "WIRED", tools=["ask_about_file", "forget_handed_file"],
       evidence=["core/wave4e_voice_tools.py:forget_handed_file",
                 "core/file_qa.py:current_files",
                 "core/funnel/tools_handlers_data_services.py:"
                 "_tool_ask_about_file"],
       ref="AUDIT gap 37: the current-file context is never "
           "consulted by the voice question path. ask_about_file "
           "-> answer_file_question -> collect_file_evidence with "
           "default roots = indexed folders only "
           "(core/file_qa.py:343). No production caller passes "
           "current_files() as roots; no brain/session code reads "
           "current_files(). A dropped file is acknowledged but "
           "'summarise this' answers from the index, not the "
           "dropped file. clear_current_files has no voice caller. "
           "Plan row W-27; closed end to end in Wave 4e: "
           "ask_about_file's handler now consults current_files() "
           "when the question says 'this' (first non-image handed "
           "file is quoted into the question so the direct-file "
           "leg reads it); two shared-seam bugs fixed on the way "
           "-- a quoted file path was misread as an unindexed "
           "folder (core/file_qa.py:_extract_folder_ref) and the "
           "'nothing indexed' gate blocked the direct-file leg "
           "even when a file was named; forget_handed_file clears "
           "the context, dispatch-proven by the gate; voice test "
           "tests/test_wave4e_voice.py TestHandedFileVoice plus "
           "regression tests in tests/test_file_qa.py."),
    _e("19-11-image-held", "19-11", "Image HELD refusal "
       "(pre-Phase 17)", "WIRED",
       evidence=["core/file_qa.py:describe_current_files"],
       ref="AUDIT (a) 19-11: behaviour as the plan specifies for "
           "pre-Phase 17 (honest HELD refusal for images). OCR "
           "deliberately not built here (Phase 17's job)"),
    # -- Phases 16, 17, 20, 21, 22 (queued, not built) --
    #    EXEMPT/deferred: nothing here exists in the tree yet, so
    #    there is nothing to wire-check. When a phase's build
    #    lands, its entries flip to WIRED (or stay EXEMPT on an
    #    owner decision) and its new tools must be named in the
    #    entry, or the coverage test fails the merge.
    _e("16a-smart-home", "16a", "Smart home control", "WIRED",
       tools=["home_list", "home_state", "home_control"],
       ref="Phase 16 (16a) BUILT on branch wave3-phase16-six: the "
           "dormant hub client woken through the HM-1 gate with "
           "three funnel tools (core/homeassistant.py); home_control "
           "is T2, bound to home_devices, verified by read-back. "
           "R-16-1 default: lights/switches only, climate refuses "
           "honestly (no set_temperature in the gate); locks/doors/"
           "cameras refuse as out of scope. Voice-path tests in "
           "tests/test_phase16_smart_home.py (real client, canned "
           "transport — the real gate runs). Flipped to WIRED at the Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on this tree, so test_phase16_trigger passes."),
    _e("16b-watching", "16b", "Watching and alerting", "WIRED",
       tools=["watch"],
       ref="Phase 16 (16b) BUILT on branch wave3-phase16-six: "
           "watch store data/watches.json; one alert per episode, "
           "re-arm on clear or after one quiet hour for a file/page "
           "that keeps changing; quiet hours 22:00-08:00 held for "
           "the morning digest; web kinds on the slow 15-minute "
           "poll, at most one check per tick; reply watches ledgered "
           "on creation + firing; WhatsApp reply watches register "
           "as waiting_on_phase14 and evaluate nothing. Voice-path "
           "tests in tests/test_phase16_watches.py (29 tests: file "
           "episode, price episode, page change, reply email, "
           "quiet-hours hold + digest, mute, cannot-evaluate, "
           "web stagger, engine hook). Flipped to WIRED at the Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on this tree, so test_phase16_trigger passes."),
    _e("16c-perfect-memory", "16c", "Perfect memory of digital "
       "life", "WIRED",
       tools=["ask_timeline", "forget_timeline_day",
              "timeline_recording"],
       ref="Phase 16 (16c) BUILT on branch wave3-phase16-six: "
           "timeline store data/timeline.jsonl (90-day retention, "
           "daily compaction) + app-session recorder (foreground "
           "tick stream, app NAME only, 20-min idle boundary, "
           "60 s floor) in core/senses_log.py; meeting stops "
           "write title + duration only; by-date query merges "
           "timeline rows + senses log + disk index by mtime "
           "(search_files_by_mtime in core/disk_index.py, the "
           "shared Phase 15 seam) + ledger. R-16-3 default: "
           "opt-in, recorder does not start until the owner says "
           "yes (asked once, remembered); until then the query "
           "ships over watcher events + meetings + ledger only "
           "and says what it cannot see. Never keystrokes, "
           "window titles, clipboard, or file contents; "
           "local-only; opt-in change ledgered in the audit "
           "chain. Voice-path tests in "
           "tests/test_phase16_timeline.py (24 tests). Flipped to WIRED at the Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on this tree, so test_phase16_trigger passes."),
    _e("16d-live-translation", "16d", "Live translation in "
       "meetings", "WIRED",
       tools=["translate_meeting"],
       ref="Phase 16 (16d) BUILT on branch wave3-phase16-six: "
           "15 s chunks in translation mode (60 s default "
           "untouched), per-segment translated field on "
           "LiveTranscript, live translate call site via "
           "audio_localise._translate_segments (Gemini), spoken "
           "translation opt-in and system-audio track only, "
           "stop-time re-translate fills gaps only, bilingual "
           "transcript file. Voice-path tests in "
           "tests/test_phase16_translation.py (live loop with fake "
           "transcribe/translate/speak, Q&A recency + bilingual "
           "lines, offline honesty, stop-time fill). Flipped to WIRED at the Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on this tree, so test_phase16_trigger passes."),
    _e("16e-pc-phone-one", "16e", "PC and phone as one", "WIRED",
       tools=["find_my_phone", "ring_my_phone",
              "phone_notifications", "notify_my_phone"],
       ref="Phase 16 (16e) BUILT on branch wave3-phase16-six: companion tokens "
           "carry last_seen (core/companion.py, refreshed on every authenticated "
           "request) + POST /api/notify and the banner on the phone page (rides "
           "the /api/status poll, expires after 5 min, tap to dismiss); Phone "
           "Link driver gains open_notifications / read_notifications "
           "(core/phone_link.py, UIA tree parse — card pass + line-run fallback, "
           "best-effort, field check corrects the names) + a 60 s watcher poll "
           "that surfaces sender + app only, never the body. R-16-7: the owner's "
           "number is asked once and remembered as a fact; ring confirms every "
           "time (one confirm — the funnel's T2 gate, passed through). R-16-4: "
           "bodies withheld until an explicit read. No GPS/live location "
           "anywhere; the Find My handoff (Google, or Apple when the paired "
           "phone's name says iPhone) opens in the real browser on a second "
           "turn. R-16-DEP-4 inherited: the Phase 8 GUI call path is still "
           "UNVERIFIED on real Windows (14c is WIRED; the Phase 8 GUI call path "
           "itself is still UNVERIFIED on real Windows) — every function refuses "
           "honestly when the driver cannot prove the state. Voice-path tests in "
           "tests/test_phase16_phone.py (30 tests). Flipped to WIRED at the "
           "Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on "
           "this tree, so test_phase16_trigger passes."),
    _e("16f-backups", "16f", "Backups and protection", "WIRED",
       tools=["backup_run_status", "backup_loss_check",
              "restore_deleted_file"],
       ref="Phase 16 (16f) BUILT on branch wave3-phase16-six: "
           "coverage list (playbooks/routines/timeline/watches/"
           "index/senses/schedule) in core/backup.py, voice status "
           "+ loss check, Recycle Bin restore; voice restore is "
           "the existing my_data import (no duplicate tool). "
           "Voice-path tests in tests/test_phase16_backups.py. "
           "Flipped to WIRED at the Phase 16 merge (2026-12-05): the four load-bearing gaps are WIRED on this tree, so test_phase16_trigger passes."),
    _e("17.1-seeing", "17.1", "Seeing like a human (charts/"
       "diagrams/photos/handwriting -- meaning, not just text)",
       "WIRED", tools=["vision_status", "vision_download"],
       ref="Phase 17.1 BUILT on branch wave3-phase17-mastery: describe seam + grounding, cloud rung, Qwen3/Granite provisioner (R-17.1 option A). Flipped to WIRED at the Phase 17.3 merge (2026-12-05): both tools registered in core/phase17_tools.py::register_all, dispatch-proven by the gate."),
    _e("17.2-new-app", "17.2", "Driving a brand-new app never "
       "seen", "WIRED", tools=["explore_app"],
       ref="Phase 17.2 BUILT on branch wave3-phase17-mastery: explore + map, vision fallback for custom-drawn UIs, map remembered via 10e playbook. Flipped to WIRED at the Phase 17.3 merge (2026-12-05): explore_app registered in core/phase17_tools.py::register_all, dispatch-proven by the gate."),
    _e("17.3-taste", "17.3", "Taste and judgment", "WIRED",
       tools=["ask_preference", "preference_status"],
       ref="Phase 17.3 BUILT on branch wave3-phase17-taste: D1-D5 taste loop on the 10e correction hook; ask_preference (T2) + preference_status (T0) registered in core/phase17_tools.py::register_all, dispatch-proven by the gate. Flipped to WIRED at the Phase 17.3 merge (2026-12-05). Known wart B-17-8 (double prompt: executor confirm + handler question) recorded in the build record, fix owed in the post-build pass."),
    _e("17.4-offline-brain", "17.4", "Offline brain as strong as "
       "cloud", "EXEMPT", reason="owner-decision",
       evidence=["core/phase17_tools.py:_offline_race_reads"],
       tools=["offline_brain_race"],
       ref="Phase 17.4 BUILT on branch wave3-phase17-mastery: M1 race battery + "
           "offline_brain_race tool, honest-numbers table. The tool "
           "dispatch-proves, but the capability as stated ('offline brain as "
           "strong as cloud') is not delivered: production returns engines={}, "
           "live=False by design (audit 4 part F §C / W-79). Owner decision "
           "D-79 (wiring-decisions-batch.md, 2026-12-06): RE-SCOPED to an "
           "honest availability report — no race is possible from this tool "
           "in production (no headless generate seam; local brains run only "
           "inside a live voice session), so the tool says plainly no race "
           "ran and reports availability only; the race itself runs only "
           "when a live session injects its engines. Corrected WIRED -> "
           "KNOWN-GAP (Wave 1) -> EXEMPT (Wave 3d, owner-decision)."),
    _e("17.5-speed-human", "17.5", "Speed against a skilled human",
       "WIRED", tools=["turn_timings"],
       ref="Phase 17.5 BUILT on branch wave3-phase17-mastery: parallel reads, layout cache, shortcut-first, re-read enforcement, prefetch, turn timings. Flipped to WIRED at the Phase 17.3 merge (2026-12-05): turn_timings registered in core/phase17_tools.py::register_all, dispatch-proven by the gate; shortcut-first/prefetch/parallel/cache are behaviours of existing voice paths (click_anywhere, pick_desktop, goal loop)."),
    _e("20-ffmpeg-audit", "20", "FFmpeg provenance audit (gating "
       "unlock)", "EXEMPT", reason="doc-only",
       ref="phase20-audit.md (~/workspace/VYUK-code-gaps): A-1–A-12 "
           "answered with sources; ruling DRIVE-ONLY throughout "
           "(A-4 lawyer reading not obtained); av wheel flagged to "
           "the owner (libx264/libx265 DLLs bundled)"),
    _e("20-video", "20", "Video cut/trim/merge/captions/export",
       "WIRED", tools=["video_probe", "video_silence_cut",
                       "video_cut_timeline", "video_captions"],
       ref="Phase 20 BUILT on branch wave3-phase20-editing: OTIO + "
           "Resolve drive path, transcript-gap silence cut, "
           "SRT/VTT sidecars (core/creative_subtitle_edit.py + "
           "core/phase20_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("20-photo", "20", "Photo crop/resize/rotate/filter/enhance/"
       "retouch", "WIRED", tools=["enhance_photo", "red_eye_fix",
                                  "remove_object", "crop_to_subject",
                                  "straighten_photo"],
       ref="Phase 20 BUILT on branch wave3-phase20-editing: Pillow "
           "ops + EXIF carry + HEIC/RAW refusal + VLM-judged "
           "enhance/crop/straighten (core/skills_photo_edit.py, "
           "core/skills_photo_helpers.py, core/phase20_tools.py::"
           "register_all), dispatch-proven by the gate."),
    _e("20-youtube", "20", "YouTube upload",
       "WIRED", tools=["youtube_upload_status",
                       "upload_youtube_video"],
       ref="Phase 20 BUILT on branch wave3-phase20-editing: confirm-gated "
           "resumable upload with read-back verify + quota ledger + Studio drive "
           "plan (core/youtube_upload.py + core/phase20_tools.py::register_all), "
           "dispatch-proven by the gate. Upload only — Studio edits/deletes/list "
           "are the separate w82-youtube-studio entry, WIRED in Wave 3d. Owner "
           "decision B-20-10 "
           "(2026-12-06, wiring-decisions-batch.md): the two prompts on "
           "upload_youtube_video (T2 + show-card confirm) are ACCEPTED for "
           "this irreversible-public action — not collapsed, not "
           "re-litigated."),
    _e("21-printing", "21", "Printing and scanning", "WIRED",
       tools=["print_this", "printer_status", "scan_page"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: "
           "print-this referent, printer status with plain-language "
           "nudges, Scan-app chain with OCR read-back "
           "(core/phase21_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("21-2fa", "21", "2FA codes (chain-breaker)", "WIRED",
       tools=["read_signin_code"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: per-time approval, "
           "never stored/logged/spoken, via the Phase 16 Notifications seam "
           "(core/phone_link.py extract_signin_code + "
           "core/phase21_tools.py::register_all), dispatch-proven by the gate. "
           "Scope: the single-code path only. The ambiguity branch (which code, "
           "when several arrive) speaks digits aloud -- see "
           "w83-2fa-digits-spoken (Wave 1, W-83; fix before any field check with "
           "a real code)."),
    _e("21-collab", "21", "Live collaboration", "WIRED",
       tools=["share_screen", "stop_sharing", "present_file",
              "next_slide", "open_shared_doc", "meeting_question"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: share / "
           "stop / present / next-slide / shared-doc / live-Q&A "
           "over the meeting anchors (core/phase21_tools.py::"
           "register_all), dispatch-proven by the gate."),
    _e("21-capture", "21", "Quick capture (\"note this down\")",
       "WIRED", tools=["notes"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: notes "
           "search action + foreground context "
           "(core/skills_notes.py + core/skills_productivity_logs.py), "
           "dispatch-proven by the gate."),
    _e("21-timers", "21", "Timers, alarms, people reminders",
       "WIRED",
       tools=["set_timer", "list_timers", "snooze_alarm",
              "dismiss_alarm", "cancel_timer"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: one voice "
           "surface over the scheduler + AlarmStore, incl. call "
           "triggers (core/scheduler.py + core/phase21_tools.py::"
           "register_all), dispatch-proven by the gate."),
    _e("21-focus", "21", "Focus mode", "WIRED",
       tools=["start_focus", "end_focus", "set_distractions",
              "focus_status"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: rung 1 "
           "soft focus only — close/minimise + quiet hours + timer "
           "(core/phase21_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("21-terminal", "21", "Terminal / developer workflows",
       "WIRED", tools=["dev_workflow"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: four "
           "named workflows, no arbitrary command "
           "(core/phase21_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("21-pc2pc", "21", "PC-to-PC remote control", "WIRED",
       tools=["connect_other_pc", "remote_control",
              "disconnect_other_pc"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: LAN-only "
           "PIN-paired companion client (core/companion_client.py + "
           "core/phase21_tools.py::register_all), dispatch-proven "
           "by the gate."),
    _e("21-eyes", "21", "Continuous blind-user eyes mode", "WIRED",
       tools=["eyes_on", "eyes_off", "eyes_status",
              "eyes_set_verbosity", "eyes_pause", "eyes_kinds"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: "
           "change-driven loop on the 10a diff, editable "
           "meaningful-change list, three verbosity levels "
           "(core/eyes.py + core/phase21_tools.py::register_all), "
           "dispatch-proven by the gate."),
    _e("21-legacy", "21", "Digital legacy", "WIRED",
       tools=["legacy_record", "legacy_status"],
       ref="Phase 21 BUILT on branch wave3-phase21-small: six "
           "questions, no defaults, encrypted with the stored "
           "backup passphrase, test-mode trigger only "
           "(core/phase21_tools.py::register_all), dispatch-proven "
           "by the gate."),
    # -- Wave 1 (2026-12-06): audit-2 gaps that had no entry (G-1) --
    _e("w14-daily-nudge", "audit2", "Daily-nudge opt-in by voice",
       "WIRED",
       tools=["daily_nudge", "scheduled_agents"],
       evidence=["core/daily_count.py:nudge_offer",
                 "core/daily_count.py:ensure_nudge_job",
                 "core/wave4f_voice_tools.py:daily_nudge"],
       ref="AUDIT-2 gap 25 (Wave 4f, W-14): daily_nudge enrols by "
           "voice (accept_offer + ensure_nudge_job — the same two "
           "calls the Settings surface makes) and scheduled_agents "
           "has a nudge action, gated like setup_digest. Enrolment "
           "is the on-demand opt-in; the first-voice-task "
           "precondition belongs to the OFFER, not enrolment. "
           "Dispatch-proven by the gate; voice proof "
           "tests/test_wave4f_voice.py DailyNudgeTests (enrol -> "
           "status -> opt-out). Field leg owed: the 7 am job "
           "actually firing on real Windows (the APScheduler "
           "engine is not installed on this Linux box).",
       owner="Wave 3 coordinator"),
    _e("w37-away-offers", "audit2", "Away-report startup offers",
       "WIRED",
       evidence=["gui/pending_recovery.py:startup_away_report_offers",
                 "gui/window_memory_activity.py:_run_startup_recovery_check"],
       ref="AUDIT-2 gap 49 (audit 4 part A, still open): "
           "startup_away_report_offers (gui/pending_recovery.py:382) had "
           "zero callers; startup_recovery_check reads ledger records "
           "only. Added Wave 1 (G-1) — the gap had no gate entry at all. "
           "Wave 4b wiring fix (2026-12-06, W-37, with W-36, shared seam): "
           "_run_startup_recovery_check (1.5 s after launch) reads the "
           "away-report offers too and lights the Activity 'While you were "
           "away' offer (count + button, refreshed on every Activity show); "
           "clicking it presents each saved report read-only "
           "(review_away_report_queue). The startup check still pops no "
           "dialog, navigates nowhere, and runs nothing. Voice-path tests "
           "in tests/test_wave4b_voice.py."),
    # -- Wave 1: audit-3 gaps (audit 4 part B) — 36 new entries --
    _e("w38-autostart", "audit3", "Auto-start by voice", "WIRED",
       tools=["set_autostart"],
       evidence=["core/presence.py:set_autostart",
                 "core/wave4f_voice_tools.py:set_autostart"],
       ref="AUDIT-3 W3-B01 (Wave 4f, W-38): set_autostart is a "
           "voice tool now (T2) — the presence.set_autostart the "
           "GUI Settings switch calls. Dispatch-proven by the "
           "gate; voice proof tests/test_wave4f_voice.py "
           "AutostartTests (injected, since the registry / "
           "launchd write cannot run on Linux). Field check still "
           "owed: the real write on real Windows.",
       owner="Wave 3 coordinator"),
    _e("w39-arm-watch", "audit3", "Arm screen-watching by voice",
       "EXEMPT", reason="owner-decision",
       evidence=["core/desktop/screen_watch.py:match_watch_command"],
       ref="AUDIT-3 W3-B02 (Wave 4f, W-39): closed by owner decision "
           "D-39 — screen-watching stays GUI-armed; the refusal "
           "stays (match_watch_command returns None for arm "
           "phrases, only stop phrases match). No voice arming "
           "built, no voice proof — the refusal IS the decision, "
           "not a gap. Revisit only if D-39 is revisited.",
       owner="Wave 3 coordinator"),
    _e("w40-folder-watch", "audit3", "Live folder watch", "WIRED",
       tools=["watch_folder", "check_watched_folders"],
       evidence=["core/desktop/folder_watch.py:FolderWatch",
                 "core/desktop/folder_watch.py:FolderWatchService",
                 "core/scheduled_agents.py:folder_watch_manifest",
                 "core/wave4f_voice_tools.py:watch_folder"],
       ref="AUDIT-3 W3-B03 (Wave 4f, W-40): the driver is a watcher "
           "SERVICE (FolderWatchService — one process-wide "
           "FolderWatch + the armed-folders store) plus a "
           "scheduled-agents poll job (kind 'folder_watch', hourly) "
           "that drains it and speaks arrivals; "
           "check_watched_folders drains on demand between polls. "
           "Dispatch-proven by the gate; voice proof "
           "tests/test_wave4f_voice.py FolderWatchTests (arm -> "
           "arrival -> check names it -> disarm, fake clock + fake "
           "backend). Field leg owed: the hourly job actually "
           "firing on real Windows (no APScheduler on this box).",
       owner="Wave 3 coordinator"),
    _e("w41-forget-fact", "audit3", "Forget a remembered fact",
       "WIRED",
       tools=["forget_fact"],
       evidence=["core/memory/memory.py:delete_fact",
                 "core/wave4f_voice_tools.py:forget_fact"],
       ref="AUDIT-3 W3-B05 (Wave 4f, W-41): forget_fact is a "
           "confirm-gated funnel tool now (T2) over "
           "MemoryStore.delete_fact — it deletes every stored fact "
           "whose key or value mentions the phrase and names what "
           "went. Dispatch-proven by the gate; voice proof "
           "tests/test_wave4f_voice.py ForgetFactTests ('Forget "
           "that I like coffee' -> 'Forgotten.' and a later search "
           "finds no coffee).",
       owner="Wave 3 coordinator"),
    _e("w42-on-this-day", "audit3", "'What happened on this day last "
       "year?'", "WIRED",
       tools=["on_this_day"],
       evidence=["core/memory/on_this_day.py:read_events",
                 "core/memory/on_this_day.py:summarise_day",
                 "core/wave4f_voice_tools.py:on_this_day"],
       ref="AUDIT-3 W3-B06 (Wave 4f, W-42): on_this_day is a voice "
           "tool now (T0) reading the milestone log through the "
           "same lines the briefing card shows — empty is a normal "
           "answer, not an error. Dispatch-proven by the gate; "
           "voice proof tests/test_wave4f_voice.py OnThisDayTests "
           "(seeded last-year milestone -> '1 year ago').",
       owner="Wave 3 coordinator"),
    _e("w43-review-inbox", "audit3", "Review what VYUK learned about "
       "me", "WIRED",
       tools=["review_learned"],
       evidence=["core/memory/review_inbox.py:collect_inbox_rows",
                 "core/wave4f_voice_tools.py:review_learned"],
       ref="AUDIT-3 W3-B07 (Wave 4f, W-43): review_learned is a "
           "voice tool now (T0) over the review inbox — conflicts "
           "first, then inferred, then unseen learned facts, each "
           "with its why; 'forget ...' removes one, 'remember ...' "
           "corrects it. Dispatch-proven by the gate; voice proof "
           "tests/test_wave4f_voice.py ReviewLearnedTests.",
       owner="Wave 3 coordinator"),
    _e("w44-gmail-modify", "audit3", "Gmail archive / delete / labels",
       "EXEMPT", reason="owner-decision",
       ref="AUDIT-3 W3-B08 (audit 4 part B, still open): no such "
           "function exists anywhere — core/google_services_gmail.py has "
           "only unread/search/triage/snooze/download/send/draft; zero "
           "Gmail modify/trash API calls. No evidence pin: there is no "
           "symbol to pin. Owner decision D-44 (2026-12-06, Wave 4b): "
           "DEFER BUILDING until the CASA answer lands — Gmail modify "
           "needs the gmail.modify scope, and whether that scope is "
           "granted (and what CASA route-D costs for it) is the open "
           "scope question tied to D-67. The row closes as "
           "blocked-by-decision, not as a fix: no functions, no tools, "
           "no voice proof. Revisit when the CASA answer lands.",
       deadline="CASA answer", owner="Owner (+ CASA answer)"),
    _e("w45-calendar-attendees", "audit3", "Calendar invites "
       "(attendees)", "WIRED",
       tools=["create_calendar_event"],
       evidence=["core/google_services_calendar.py:create_event"],
       ref="AUDIT-3 W3-B09 (audit 4 part B, still open): create_event "
           "(core/google_services_calendar.py:512-514) had no attendees "
           "param; the registered create_calendar_event declaration "
           "likewise had none. Wave 4b wiring fix (2026-12-06, W-45): "
           "an attendees param (guest email addresses, list or "
           "comma-separated) on both — a name without an @ is refused, "
           "never silently dropped, and a guest the API drops from the "
           "created event is warned about, never a silent solo event. "
           "Voice-path tests in tests/test_wave4b_voice.py."),
    _e("w46-calendar-edit", "audit3", "Calendar edit details",
       "WIRED",
       tools=["update_calendar_event"],
       evidence=["core/google_services_calendar.py:update_calendar_event"],
       ref="AUDIT-3 W3-B10 (audit 4 part B, still open): zero "
           "update_calendar_event / edit_calendar hits anywhere in "
           "core/ (outside tests); only create / reschedule / cancel "
           "were registered. Wave 4b wiring fix (2026-12-06, W-46): "
           "update_calendar_event written + registered (T3, "
           "confirm-gated) — title/description/location edits by id "
           "or by title (+ date), verified by a re-read GET after the "
           "patch (A5-sysreadback). Moving to a new time stays "
           "reschedule_calendar_event's job. Voice-path tests in "
           "tests/test_wave4b_voice.py."),
    _e("w47-list-contacts", "audit3", "List all contacts", "WIRED",
       tools=["list_contacts"],
       evidence=["core/skills_admin_schedules.py:list_contacts",
                 "core/skills_admin_schedules.py:list_contacts_voice"],
       ref="AUDIT-3 W3-B12 (audit 4 part B, still open): no "
           "list_contacts in the registry; list_contacts "
           "(core/skills_admin_schedules.py:42) is GUI-only; "
           "contact_card show is per-person, not a list-all. Plan row "
           "W-47; closed end to end in Wave 4a: list_contacts "
           "registered in core/skills_admin.py (handler "
           "list_contacts_voice, spoken list capped at 20, full list "
           "in the result), dispatch-proven by the gate; voice test "
           "tests/test_wave4a_voice.py ListContactsTests."),
    _e("w48-people-graph", "audit3", "People graph ('How do I know "
       "X?')", "WIRED",
       tools=["how_do_i_know", "remember_connection"],
       evidence=["core/social_people_graph.py:add_edge",
                 "core/social_people_graph.py:load_default_graph",
                 "core/wave4f_voice_tools.py:remember_connection"],
       ref="AUDIT-3 W3-B13 (Wave 4f, W-48): the population seam is "
           "MANUAL user-stated entry only — the module's provenance "
           "rule (no inferred edges, ever) rules out contacts "
           "import / calendar attendees / message history; "
           "remember_connection stores only what the owner states "
           "(provenance 'user_stated <date>'), and how_do_i_know "
           "reads the graph back (connections, path + mutuals). "
           "Dispatch-proven by the gate; voice proof "
           "tests/test_wave4f_voice.py PeopleGraphTests.",
       owner="Wave 3 coordinator"),
    _e("w49-webrtc-call", "audit3", "WebRTC calls", "EXEMPT",
       reason="owner-decision",
       evidence=["core/desktop/call_control.py:make_invitation"],
       ref="AUDIT-3 W3-B15 (audit 4 part B): make_invitation "
           "(core/desktop/call_control.py:680) has zero callers; "
           "docstring still says it 'does NOT wire a voice entry "
           "point (Stage 1 hold)'. Owner decision D-49 "
           "(wiring-decisions-batch.md): KEEP the WebRTC hold — the "
           "whole subsystem is deferred for no proven need (SIP "
           "already covers calling); revisit after the pass. Plan row "
           "W-49 closed by decision in Wave 4a: no make_invitation "
           "voice tool built, no voice proof — the hold is the "
           "decision, not a gap.",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("w50-whatsapp-read", "audit3", "Read incoming WhatsApp",
       "WIRED",
       tools=["social_send"],
       evidence=["core/social_send.py:_action_read"],
       ref="AUDIT-3 W3-B16 (audit 4 part B, still open): social_send "
           "actions are only status/events/prepare/open/send/verify "
           "(core/social_send.py:722-748); no read/inbox action. Plan "
           "row W-50; closed end to end in Wave 4a: the read action "
           "on social_send (core/social_send.py:_action_read) opens "
           "the bare chat link and returns the recent messages as "
           "read, header-proven, never summarised from memory; "
           "dispatch-proven by the gate; voice test "
           "tests/test_wave4a_voice.py WhatsAppReadTests."),
    _e("w51-message-platforms", "audit3", "Messaging beyond WhatsApp",
       "WIRED",
       tools=["social_send"],
       evidence=["core/social_send.py:build_tg_link"],
       ref="AUDIT-3 W3-B17 (audit 4 part B, still open): social_send is "
           "WhatsApp-only (_PLATFORM = 'whatsapp', "
           "core/social_send.py:121); non-WhatsApp is refused at "
           ":718-720. Owner decision D-51 (wiring-decisions-batch.md): "
           "Telegram next. Plan row W-51; closed end to end in Wave "
           "4a: Telegram sends the same chain over the official t.me "
           "link (core/social_send.py:build_tg_link, platform enum "
           "whatsapp/telegram); Messenger and Instagram stay "
           "deferred by D-51 and the schema itself refuses them. "
           "Dispatch-proven by the gate; voice test "
           "tests/test_wave4a_voice.py TelegramSendTests."),
    _e("w52-add-bookmark", "audit3", "Add a browser bookmark",
       "WIRED",
       tools=["add_bookmark"],
       evidence=["core/desktop/browser_history.py:add_browser_bookmark"],
       ref="AUDIT-3 W3-B19 (Wave 4f, W-52): add_bookmark is a "
           "confirm-gated funnel tool now (T2) — the add path "
           "browser_bookmarks never had: Chromium only (Firefox "
           "refused honestly, places.sqlite is locked while it "
           "runs), atomic replace with a size+mtime guard, a "
           "duplicate URL is reported not duplicated. "
           "Dispatch-proven by the gate; voice proof "
           "tests/test_wave4f_voice.py BookmarkTests (add -> 'List "
           "my bookmarks' shows it).",
       owner="Wave 3 coordinator"),
    _e("w53-grant-site", "audit3", "Grant a site (click-anywhere "
       "promise)", "WIRED",
       tools=["grant_site"],
       evidence=["core/browser/extension_route.py:request_site_grant",
                 "core/wave4f_voice_tools.py:grant_site"],
       ref="AUDIT-3 W3-B20 (Wave 4f, W-53): grant_site is a "
           "confirm-gated funnel tool now (T2) over "
           "request_site_grant — the click-anywhere promise, kept: "
           "the browser is asked for the site and the grant is "
           "stored only when the browser confirms it. "
           "Dispatch-proven by the gate; voice proof "
           "tests/test_wave4f_voice.py GrantSiteTests (confirmed -> "
           "'Done — example.com is granted'; unconfirmed -> nothing "
           "stored).",
       owner="Wave 3 coordinator"),
    _e("w54-briefing-voice", "audit3", "Briefing enable / re-time by "
       "voice", "WIRED",
       tools=["app_settings"],
       evidence=["core/app_settings.py:SETTINGS"],
       ref="AUDIT-3 W3-B21 (audit 4 part B, still open): presence keys "
           "exist (core/config_spec.py:913-914) but were NOT in the "
           "voice-settable allowlist — app_settings SETTINGS "
           "(core/app_settings.py:170+) listed only theme/orb/voices/"
           "language/earcons/suggestions/tts_loudness/voice_auto_switch/"
           "calendar_quiet/cloud_provider. Wave 4b wiring fix "
           "(2026-12-06, W-54): briefing_enabled (toggle) + "
           "briefing_time ('HH:MM'; '8 am' parses to '08:00') added to "
           "the allowlist, the voice validator, and the app_settings "
           "tool description — the write is the presence QSettings key "
           "itself, which IS the live read for the fire path, so voice "
           "and the fire can never drift. Voice-path tests in "
           "tests/test_wave4b_voice.py."),
    _e("w55-updater-voice", "audit3", "Update check / download / "
       "rollback by voice", "WIRED",
       tools=["check_for_updates", "download_update", "rollback_update"],
       evidence=["core/health/updater_check.py:check",
                 "core/health/updater.py:download_and_stage",
                 "core/health/updater.py:rollback_to_previous",
                 "core/wave4f_voice_tools.py:download_update"],
       ref="AUDIT-3 W3-B22 (Wave 4f, W-55): download_update + "
           "rollback_update are confirm-gated funnel tools now "
           "(T2) over the signature-verified feed check — and the "
           "'Check for updates' proof is Wave 4c's check_for_updates "
           "(W-72), REUSED, not rebuilt: no second check tool "
           "exists. Dispatch-proven by the gate; voice proof "
           "tests/test_wave4f_voice.py UpdateVoiceTests.",
       owner="Wave 3 coordinator"),
    _e("w56-doctor-voice", "audit3", "Doctor self-tests by voice",
       "WIRED",
       tools=["run_doctor"],
       evidence=["doctor.py:main",
                 "doctor.py:_CHECKS",
                 "core/wave4f_voice_tools.py:run_doctor"],
       ref="AUDIT-3 W3-B23 (Wave 4f, W-56): run_doctor is a "
           "confirm-gated funnel tool now (T2) — the self-tests run "
           "in-process with stdout captured and the verdict spoken "
           "(counts + the failures named). Default is the safe "
           "local subset only: no network, no live mic, no real "
           "browser, no brain load (check_brain, cloud doors, "
           "world, capability probes, real Chrome, MCP, Home "
           "Assistant, microphone, mic drops, Piper, watchers "
           "excluded); any check runs by name. Dispatch-proven by "
           "the gate; voice proof tests/test_wave4f_voice.py "
           "DoctorTests.",
       owner="Wave 3 coordinator"),
    _e("w57-private-mode-voice", "audit3", "Toggle private mode by "
       "voice", "WIRED",
       tools=["app_settings"],
       evidence=["core/config_spec.py:private_mode",
                 "core/app_settings.py:SETTINGS",
                 "core/app_settings.py:set_setting"],
       ref="AUDIT-3 W3-B24 (Wave 4f, W-57): private_mode joined the "
           "app_settings SETTINGS allowlist (toggle) — the write is "
           "the config field + .env, the same two stores the "
           "Settings toggle writes, and the field is the live read "
           "for the store gate, so voice and the pill can never "
           "drift. Dispatch-proven by the gate; voice proof "
           "tests/test_wave4f_voice.py PrivateModeTests (on -> "
           "config.private_mode True, off -> False).",
       owner="Wave 3 coordinator"),
    _e("w58-stop-goal", "audit3", "Stop a running goal", "WIRED",
       tools=["stop_goal"],
       evidence=["core/brain/goal_client_supply.py:stop_goal_handler",
                 "core/funnel/tool_classification.py:_FREE_BY_DESIGN"],
       ref="AUDIT-3 W3-B25 (audit 4 part B): was KNOWN-GAP — no "
           "stop_goal in the registry; barge-in stopped speech, not "
           "the run. Wave 2 fix: stop_goal registered in the mind "
           "pack (core/funnel/tools_handlers_pack_core2.py:"
           "_register_mind_tools), handler "
           "core/brain/goal_client_supply.py:stop_goal_handler trips "
           "the failsafe (trip_now, the goal pill / panic-hotkey "
           "trip), so the goal loop halts at its next step boundary "
           "via stop_interruption_check(); free-by-design "
           "\"app-state\" — confirm NONE, a stop never asks "
           "permission. Dispatch-proven by the gate (Part A); "
           "voice-path test tests/test_wave2_safety_voice.py. "
           "Plan row W-58; fixed in Wave 2."),
    _e("w59-volume-mac", "audit3", "Volume steps / mute on macOS",
       "WIRED",
       tools=["adjust_volume"],
       evidence=["core/funnel/tools_handlers_command_url.py:_tool_adjust_volume_mac",
                 "core/desktop/volume_control.py:set_master_volume",
                 "core/platform/_macos_audio.py:CoreAudioBackend"],
       ref="AUDIT-3 W3-M02 + W3-M16 (audit 4 part B — one handler, "
           "two rows): Wave 4d wires _tool_adjust_volume to the "
           "CoreAudio master volume on darwin "
           "(core/funnel/tools_handlers_command_url.py:"
           "_tool_adjust_volume_mac): steps through "
           "volume_control.set_master_volume (5% per step, "
           "clamped 0-100, read back), mute toggles through "
           "volume_control.master_mute — the same backend "
           "set_volume_level uses, so the read-back comparison "
           "and the CoreAudio-unavailable refusal are shared. "
           "Voice proof: tests/test_wave4d_voice.py "
           "AdjustVolumeMacTests (fake CoreAudio, darwin) — down "
           "3 steps 50% -> 35%, up 2 steps -> 60%, mute toggles, "
           "missing CoreAudio is honest. Mac field check still "
           "OPEN (U-MAC-1): no real Mac run — 'Turn the volume "
           "down' must move a real output device. Plan row W-59; "
           "fixed in Wave 4d."),
    _e("w60-mic-mute-mac", "audit3", "Microphone mute on macOS",
       "WIRED",
       tools=["set_microphone_mute"],
       evidence=["core/skills_media_audio.py:set_microphone_mute",
                 "core/skills_system_tuning.py:_mic_control_mac"],
       ref="AUDIT-3 W3-M03 (audit 4 part B): Wave 4d adds the darwin "
           "leg to set_microphone_mute "
           "(core/skills_media_audio.py): it delegates to "
           "mic_control's osascript path "
           "(core/skills_system_tuning.py:_mic_control_mac) — mute "
           "is input volume 0, unmute restores the level VYUK last "
           "saw (or 50%), the set is read back — so the two tools "
           "never disagree about what 'muted' means on a Mac. "
           "Voice proof: tests/test_wave4d_voice.py MicMuteMacTests "
           "(fake osascript volume settings, darwin) — mute, "
           "unmute-restores-70, toggle, silent osascript is honest. "
           "Mac field check still OPEN (U-MAC-1): no real Mac run — "
           "'Mute my microphone' must mute a real input. Plan row "
           "W-60; fixed in Wave 4d."),
    _e("w61-move-window-mac", "audit3", "Move window on macOS",
       "WIRED",
       tools=["monitor_control"],
       evidence=["core/platform/_macos_native.py:move_window_to_display",
                 "core/skills_plus_devices.py:_monitor_control_mac"],
       ref="AUDIT-3 W3-M04 (audit 4 part B): Wave 4d implements the "
           "Mac move. CHOSEN API (the plan's open question, "
           "recorded in the code): Accessibility — "
           "AXUIElementSetAttributeValue(kAXPositionAttribute) on "
           "the window resolved by title — NOT Quartz positioning "
           "(CGWindowList is read-only; Quartz has no public move "
           "call) and NOT a synthetic drag (guesswork, rightly "
           "refused before). The move lives in MacNative."
           "move_window_to_display (core/platform/_macos_native.py, "
           "dispatched as windows('move_window')), reached from "
           "monitor_control's darwin leg through the platform "
           "backend; it resolves by title (exact wins, one "
           "substring match proceeds, several refuse listing "
           "titles), restores from minimised, sets the position "
           "(+40/+40 on the target display, mirroring the Windows "
           "leg), reads it back and checks the window's centre "
           "against the target display. Display numbering is "
           "primary-first then left-to-right (the Windows "
           "convention). Voice proof: tests/test_wave4d_voice.py "
           "MacMoveNativeTests (fake pyobjc frameworks) + "
           "MonitorControlMacVoiceTests (real funnel dispatch) — "
           "move to display 2 lands at the computed Quartz point "
           "and reads back, ambiguous/no-window/bad-index/untrusted "
           "all refuse honestly. Mac field check still OPEN "
           "(U-MAC-1): no real Mac run — 'Move Chrome to the other "
           "monitor' must move a real window, and the display "
           "numbering must be compared against 'list' on a real "
           "multi-display Mac. Plan row W-61; fixed in Wave 4d."),
    _e("w62-winget-mac", "audit3", "winget on macOS / Homebrew",
       "EXEMPT",
       reason="owner-decision",
       evidence=["core/skills_system_apps_startup.py:_engine_unavailable_prose"],
       ref="AUDIT-3 W3-M05 (audit 4 part B): owner decision D-62 "
           "(~/workspace/VYUK-wiring-decisions-batch.md, delegated "
           "decisions table): RECORD 'VYUK does not manage Mac "
           "packages' — do NOT build Homebrew management. Wave 4d "
           "records it: the darwin refusal in "
           "_engine_unavailable_prose "
           "(core/skills_system_apps_startup.py) now speaks the "
           "recorded phrase verbatim ('VYUK does not manage Mac "
           "packages'), and the voice test "
           "(tests/test_wave4d_voice.py WingetMacDecisionTests) "
           "dispatches winget_install on darwin and hears it. No "
           "Homebrew path is built, in any of the five winget "
           "tools. Plan row W-62; closed by decision in Wave 4d."),
    _e("w63-tesseract-intel", "audit3", "Tesseract Intel slice (Mac)",
       "WIRED",
       evidence=["installer/check_mac_pack.py:check_mac_pack",
                 "installer/check_mac_pack.py:_lipo_archs"],
       ref="AUDIT-3 W3-M06 (audit 4 part B): Wave 4d wrote the "
           "universal-Tesseract design as tests + gate, but the "
           "workflow change itself never landed — and the design "
           "it described is unbuildable at $0: the Intel slice "
           "was to come from a build-intel-tesseract job on "
           "macos-15-intel (a paid larger runner, out under the "
           "$0 rule), and there is NO x86_64 macOS Homebrew "
           "bottle for 5.5.5 (formula API verified 2026-12-06, "
           "arm64-only macOS bottles). Mac installer Phase 1 "
           "implements the merge instead, in the Tesseract "
           "staging step (.github/workflows/build-mac-dmg.yml): "
           "the arm64 Homebrew bottle lipo'd with the "
           "conda-forge osx-64 tesseract 5.5.5 slice (micromamba "
           "pinned 2.10.0, --platform=osx-64), the Intel "
           "binary's @rpath loads rewritten to "
           "@executable_path/lib, every staged lib lipo'd with "
           "its Intel counterpart (closure over the Intel "
           "binary's loads), and both arches verified in the "
           "step and by the Group A gate "
           "(installer/check_mac_pack.py, lipo -archs). The "
           "Intel slice is NOT executed on the runner (no "
           "Rosetta there) — its proof is structural. "
           "Pre-existing limitation, recorded in the workflow "
           "comment and NOT fixed here: the arm64 step rewrites "
           "only the binary's load commands, not the staged "
           "libs' internal loads, so a staged libtesseract "
           "still points at /opt/homebrew for liblept on a user "
           "Mac; the Intel side mirrors the same treatment. "
           "Proof: tests/test_wave4d_voice.py TesseractIntelTests "
           "(workflow text + gate behaviour on a staged pack). The "
           "workflow itself has NEVER RUN (U-MAC-1) — the first "
           "Mac-runner proof is still owed. No voice proof applies. "
           "Plan row W-63; design + gate fixed in Wave 4d, merge "
           "implemented in Mac installer Phase 1."),
    _e("w64-host-launcher-mac", "audit3", "Host-launcher Mach-O "
       "binary (Mac)", "WIRED",
       evidence=["core/browser/install_register.py:darwin_launcher_path"],
       ref="AUDIT-3 W3-M07 (audit 4 part B): Wave 4d verifies the "
           "build chain on Linux and fixes what it finds. The "
           "chain is coherent: installer/build_host_launcher_mac.sh "
           "builds browser_extension/host_launcher as universal2 "
           "(clang -arch arm64 -arch x86_64, lipo -archs + file "
           "verification), the CI step runs it before the freeze "
           "and fails if the binary is missing, the Mac spec's "
           "browser_extension datas carry it into the .app, and "
           "darwin_launcher_path (the evidence pin — the Python "
           "seam the binary plugs into) resolves it frozen or "
           "from source. Defect found and fixed: the script's "
           "--install-into comment named "
           "Contents/Resources/browser_extension as the FIRST "
           "frozen candidate; darwin_launcher_path tries "
           "Contents/Frameworks/_internal first. Proof: "
           "tests/test_wave4d_voice.py HostLauncherMacTests (the "
           "script refuses on Linux with rc 1 and produces "
           "nothing; the CI step is ordered before the freeze). "
           "The built binary STILL needs a Mac runner — the "
           "workflow has never run (U-MAC-1) — so this row is "
           "wired-but-unproven on a real Mac. No voice proof "
           "applies. Plan row W-64; fixed in Wave 4d."),
    _e("w65-launch-app-mac", "audit3", "Launch application on macOS",
       "WIRED",
       tools=["launch_application"],
       evidence=["core/funnel/tools_handlers_capture_launch.py:_tool_launch_app_mac",
                 "core/funnel/tools_handlers_capture_launch.py:_mac_open_app"],
       ref="AUDIT-3 W3-M08 (audit 4 part B): Wave 4d adds the darwin "
           "leg to _tool_launch_app "
           "(core/funnel/tools_handlers_capture_launch.py:"
           "_tool_launch_app_mac): the ladder is (1) a path or .app "
           "opens directly, (2) a bundle in /Applications or "
           "~/Applications, (3) 'open -a <name>' — Launch Services, "
           "the CLI front for NSWorkspace launch, so no new pyobjc "
           "dependency — with 17 friendly aliases (chrome -> "
           "Google Chrome, code -> Visual Studio Code, settings -> "
           "System Settings, ...), (4) a PATH fallback. Every launch "
           "is verified by polling the process name for up to 3 s "
           "and reported confirmed or honestly unconfirmed. Voice "
           "proof: tests/test_wave4d_voice.py LaunchAppMacTests "
           "(fake osascript/pgrep on darwin) — bundle open, open -a "
           "fallback, --args, PATH fallback, unknown app is honest. "
           "Mac field check still OPEN (U-MAC-1): no real Mac run — "
           "'Open Chrome' must open a real Chrome. Plan row W-65; "
           "fixed in Wave 4d."),
    _e("w66-host-launcher-win-hang", "audit3", "Windows host-launcher "
       "relay hang", "WIRED",
       evidence=["tests/test_wave4d_voice.py:WindowsRelayTests"],
       ref="AUDIT-3 W3-M12 (audit 4 part B): Wave 4d ports the Mac "
           "stdin-close to the Windows relay "
           "(browser_extension/host_launcher.c): RelayArgs gains "
           "close_to + a single-owner closed_to flag "
           "(InterlockedExchange); the stdin relay thread now "
           "closes the child's stdin write end when the direction "
           "ends, and wmain claims the same flag instead of "
           "closing unconditionally, so the handle is closed "
           "exactly once. The evidence pin is the test class — the "
           "fix is C source, which has no Python symbol to pin. "
           "Proof: tests/test_wave4d_voice.py WindowsRelayTests — "
           "the fixed launcher cross-compiles clean (MinGW, "
           "-Wall -Wextra, no warnings) and, run under Wine, a "
           "child that reads stdin to EOF exits (rc 0, 0.1 s); the "
           "pre-fix launcher built from git HEAD hangs past 30 s, "
           "so the test is discriminating. No voice proof applies. "
           "The C-L26 join bug (:281-292) is a different bug and "
           "was NOT touched. Note for the coordinator: the Mac "
           "launcher has the same latent double-close "
           "(close(to_child[1]) in main after waitpid while the "
           "relay thread may have already closed it) — out of "
           "scope for W-66, left unchanged. Plan row W-66; fixed "
           "in Wave 4d."),
    _e("w67-consent-scopes", "audit3", "Consent scopes vs copy + "
       "CASA", "KNOWN-GAP",
       evidence=["core/google_signin.py:VYUK_SCOPES",
                 "core/google_services_token.py:SCOPES"],
       ref="AUDIT-3 W3-C01 (audit 4 part B, still open): gmail.readonly "
           "+ gmail.compose still in the default consent "
           "(VYUK_SCOPES core/google_signin.py:84-90, SCOPES "
           "core/google_services_token.py:36-42); the code documents the "
           "reversal but the scopes, the CASA consequence, and the "
           "contradiction with the onboarding copy are all still live. "
           "Wave 4c (W-67, D-67): the copy-vs-scope audit is DONE — "
           "~/workspace/VYUK-wiring-wave4c-scope-audit.md — 7 copy "
           "items contradict the scopes (onboarding_pages.py:1023, "
           "README.md:14, PRIVACY.md:74-79, LEGAL_GAPS.md S7/S10, "
           "doctor.py, ARCHITECTURE.md:582-588) and the reconciliation "
           "plan is recorded there; VYUK_SCOPES is authoritative. The "
           "row stays KNOWN-GAP: no copy is changed until the CASA "
           "route-D answer lands, and the final scope list is blocked "
           "on it (plan §5).",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("w68-is-connected", "audit3", "is_connected() never talks to "
       "Google", "WIRED",
       tools=["google_connection_status"],
       evidence=["core/google_services_token.py:is_connected_live",
                 "core/google_services_token.py:_probe_google_live",
                 "core/phase18_voice_tools.py:google_connection_status"],
       ref="AUDIT-3 W3-C02 (Wave 4c, W-68): is_connected_live() probes "
           "Google with one Gmail profile GET (core/google_services_"
           "token.py:_probe_google_live): 200 = live, 401 = dead at "
           "Google, 403 = live token / missing scope, anything else = "
           "unknown and falls back to the local answer, never cached. "
           "Cached per token file for 300 s, keyed by a SHA-256 "
           "fingerprint of the token text; the voice tool forces a "
           "fresh probe. Voice proof: tests/test_wave4c_voice.py — "
           "revoked (401) -> 'No — reconnect', live (200) -> 'Yes', "
           "no token -> 'No'. Field check still owed: a real revoke "
           "in the Google account, then 'Is Google connected?' by "
           "voice.",
       owner="Wave 3 coordinator"),
    _e("w69-revoke-timeout", "audit3", "Revoke timeout still 3 s",
       "WIRED",
       evidence=["core/google_services_token.py:GOOGLE_REVOKE_TIMEOUT_S",
                 "core/google_services_token.py:disconnect"],
       ref="AUDIT-3 W3-C03 (Wave 4c, W-69): the revoke timeout is 10 s "
           "now, as the named constant GOOGLE_REVOKE_TIMEOUT_S "
           "(core/google_services_token.py), used by disconnect() — "
           "urllib.request.urlopen(req, timeout=GOOGLE_REVOKE_TIMEOUT_S). "
           "Voice proof is the timeout value itself (a slow-connection "
           "revoke is a field check): tests/test_wave4c_voice.py pins "
           "the constant at 10 and that disconnect() uses it.",
       owner="Wave 3 coordinator"),
    _e("w70-connect-google", "audit3", "Voice 'Connect Google'",
       "WIRED",
       tools=["connect_google"],
       evidence=["core/phase18_voice_tools.py:connect_google",
                 "core/google_signin.py:connect_all"],
       ref="AUDIT-3 W3-C04 (audit 4 part B, still open): zero "
           "google_signin / connect_all / disconnect_all hits in "
           "core/funnel/; no google-connect tool in the registry. "
           "GUI-only. Plan row W-70; closed end to end in Wave 4a: "
           "connect_google registered in "
           "core/phase18_voice_tools.py (T2, confirm-gated; "
           "already-connected refuses, naming the account — "
           "disconnect first, then connect, to switch), "
           "dispatch-proven by the gate; the disconnect half is "
           "W-20, reused, not duplicated. Voice test "
           "tests/test_wave4a_voice.py ConnectGoogleTests."),
    _e("w71-quota-seam", "audit3", "vyuk-quota-test seam", "EXEMPT",
       reason="owner-decision",
       ref="AUDIT-3 W3-C05: no vyuk-quota-test seam in code — zero "
           "vyuk-quota-test / x-goog-user-project hits in core/ or "
           "gui/; only vyuk-515320 is wired (core/gemini_oauth.py:5,"
           "124). Owner decision D-71 (plan §4): do NOT build the "
           "quota seam — the test runs against vyuk-515320 directly "
           "(option (a)), which works without it. Closed by decision "
           "in Wave 4c; no code, no voice proof. Revisit only if the "
           "decision is revisited.",
       deadline="triage after Wave 3", owner="Wave 3 coordinator"),
    _e("w72-feed-signature", "audit3", "Update feed unsigned",
       "WIRED",
       tools=["check_for_updates"],
       evidence=["core/health/updater_check.py:check",
                 "core/health/updater_verify.py:_verify_feed_signature",
                 "core/update_voice_tools.py:check_for_updates"],
       ref="AUDIT-3 W3-C07 (Wave 4c, W-72): the checker verifies the "
           "detached Ed25519 signature before parsing anything "
           "(core/health/updater_check.py:check -> "
           "core/health/updater_verify.py:_verify_feed_signature, "
           "base64 .sig beside updates.json, pinned key "
           "PINNED_UPDATE_PUBLIC_KEY from the offline release seed — "
           "the same key arrangement as the plugin manifests). The "
           "voice tool check_for_updates speaks the state (available "
           "/ up to date / untrusted / not offered / revoked / "
           "no_feed / error) and never repeats an untrusted feed. "
           "Voice proof: tests/test_wave4c_voice.py — a loopback "
           "feed signed with a TEST seed (the production seed never "
           "leaves the owner): signed 6.4.0 -> trusted and offered, "
           "tampered bytes -> untrusted, current 6.3.0 -> up to date, "
           "missing .sig -> untrusted. The production updates.json.sig "
           "itself is a release-time owner step (the seed is offline) "
           "and is NOT in this repo; docs/update-feed/README.md "
           "records that the feed must not be published until it "
           "exists.",
       owner="Wave 3 coordinator"),
    _e("w73-slim-installer", "audit3", "Slim installer not built",
       "WIRED",
       evidence=["installer/vyuk.spec:_slim_assets_datas",
                 "installer/check_lite_pack.py:check_lite_pack"],
       ref="AUDIT-3 W3-C08 (Wave 4c, W-73): the slim spec is built — "
           "installer/vyuk.spec _slim_assets_datas() stages Whisper "
           "small at assets/whisper/ when present plus the OCR "
           "tessdata, and NEVER stages top-level models/ or voices/; "
           "VYUK_REQUIRE_WHISPER=1 fails the freeze when the snapshot "
           "is absent. installer/check_lite_pack.py --whisper-only is "
           "the slim gate (Whisper row only, ~1.0 GB slim target). "
           "The workflow stages Whisper per-file from "
           "Systran/faster-whisper-small and verifies "
           "dist\\vyuk\\assets\\whisper\\model.bin present with "
           "models/ and voices/ absent. installer/vyuk.iss carries "
           "MinVersion=10.0.17763 (Windows 10 1809, the Qt6 floor), "
           "an InitializeSetup disk-space check (3 GB free, actual "
           "numbers in the message, silent-install safe) and "
           "ExtraDiskSpaceRequired=1073741824. No voice proof — proof "
           "is the installer on a fresh PC, which still needs a real "
           "Windows run (the slim build itself is the installer "
           "track's work; PyInstaller + Inno Setup are Windows-only).",
       owner="Wave 3 coordinator"),
    # -- Wave 1: audit-4 new gaps (parts C/D/F) — 19 new entries --
    _e("w74-installer-voice-setup-promise", "audit4", "Installer "
       "promises 'voice setup mode'", "WIRED",
       evidence=["core/setup_voice.py:VoiceSetupDriver",
                 "core/setup_voice.py:voice_setup_requested",
                 "gui/window_shell_onboarding.py:start_voice_setup"],
       ref="Plan W-74 (F-34, Wave 4c, D-74): the mode is built — "
           "installer/vyuk.iss [Run] launches vyuk.exe --voice-setup, "
           "main.py translates the flag to VYUK_VOICE_SETUP=1 before "
           "the Qt import, _run_onboarding branches to "
           "start_voice_setup() (full first run only, never the "
           "choice-only prompt), and the VoiceSetupDriver "
           "(core/setup_voice.py) speaks each stage's question, shows "
           "the matching dialog page, handles repeat/back/skip/stop, "
           "stays on interaction when the user cannot hear VYUK, and "
           "speaks the unvoiceable google_sign_in step and waits for "
           "done/skip-sign-in. _on_transcript routes utterances to "
           "the driver while it is active. The driver is the reusable "
           "seam for W-23 (Wave 4e); onboarding itself is not "
           "rewritten. Voice proof: tests/test_wave4c_voice.py — "
           "flag/env, main.py dispatch, .iss [Run] flag, onboarding "
           "branch, transcript routing, and the driver's full run "
           "plus repeat/back/skip/stop/no/unknown/skip-sign-in. The "
           "real-install check (install, launch, voice setup runs) "
           "is a field-check item.",
       owner="Wave 3 coordinator"),
    _e("w75-timeline-compaction", "audit4", "Timeline 90-day "
       "compaction never runs", "WIRED",
       tools=["ask_timeline"],
       evidence=["core/senses_log.py:maybe_compact_timeline"],
       ref="AUDIT-4 C-16c-1 (audit 4 part C): compact_timeline "
           "(core/senses_log.py:405) had zero callers; the timeline grew "
           "unbounded. Wave 3d fix: maybe_compact_timeline (once-a-day "
           "guard via data/timeline_compact.json) rides the RoutineScheduler "
           "tick and the startup deferred checks; ask_timeline answers "
           "'How much history do you keep?' with '90 days'. Flipped to "
           "WIRED (Wave 3d): ask_timeline dispatch-proven by the gate; "
           "voice-path test tests/test_wave3d_voice.py."),
    _e("w76-flush-session", "audit4", "Last session before shutdown "
       "never lands in the timeline", "WIRED",
       tools=["ask_timeline"],
       evidence=["core/senses_log.py:flush_session"],
       ref="AUDIT-4 C-16c-2 (audit 4 part C): flush_session "
           "(core/senses_log.py:589) had zero callers; sessions closed "
           "only on app-switch or idle gap. Wave 3d fix: MainWindow "
           "closeEvent flushes the session (gui/window_memory_watchers.py), "
           "and record_foreground flushes at the day boundary. Flipped to "
           "WIRED (Wave 3d): ask_timeline dispatch-proven by the gate; "
           "voice-path test tests/test_wave3d_voice.py."),
    _e("w77-adapter-graduate", "audit4", "Explored app adapters can "
       "never graduate", "WIRED",
       tools=["explore_app"],
       evidence=["core/desktop/app_adapters.py:note_adapter_session"],
       ref="AUDIT-4 C-17.2-1 (audit 4 part C): the "
           "second-session counter had no caller — note_adapter_session"
           "(app_id, True) was never called on verified task completion, "
           "so maps stayed UNPROVEN forever. Wave 3d fix: record_task_lesson "
           "notes the session on the verified-completed path only (the app "
           "derived from the foreground, or the caller's app_id). Flipped to "
           "WIRED (Wave 3d): explore_app dispatch-proven by the gate; "
           "voice-path test tests/test_wave3d_voice.py."),
    _e("w78-forget-preference", "audit4", "No voice way to forget a "
       "preference", "WIRED",
       tools=["forget_preference"],
       evidence=["core/memory/learning.py:forget_preference"],
       ref="AUDIT-4 C-17.3-1 (audit 4 part C): "
           "forget_preference (core/memory/learning.py:1523) had zero "
           "callers. Owner decision D-78 (wiring-decisions-batch.md): "
           "build the forget-preference voice tool. Wave 3d fix: "
           "forget_preference tool (T2, confirm-gated, in "
           "core/phase17_tools.py::register_all) + B-17-8 — the executor "
           "skips the generic confirm for ask_preference, since the "
           "question itself is the confirmation. Flipped to WIRED (Wave "
           "3d): forget_preference dispatch-proven by the gate; voice-path "
           "test tests/test_wave3d_voice.py."),
    _e("w80-video-transcribe", "audit4", "No voice path to transcribe "
       "a video file", "WIRED",
       tools=["transcribe_video"],
       evidence=["core/meeting.py:transcribe_video_segments"],
       ref="AUDIT-4 D-20-1 (audit 4 part D): silence-cut / "
           "captions inputs were unproducible — transcribe was .wav-only "
           "(_transcribe_wav, core/meeting.py:478). Owner decision D-80 "
           "(wiring-decisions-batch.md): evaluate Whisper on audio via a "
           "cleared path, then Resolve-driven transcribe, then re-scope. "
           "Path (1) WON: asr.transcribe_file_with_words passes the file "
           "path straight to faster-whisper, which decodes the audio "
           "stream itself (its bundled av) — no new dependency, no ffmpeg "
           "binary, no new licence footprint; Resolve Free has no "
           "speech-to-text (Studio paid feature), so path (2) was not "
           "tried; re-scope (3) was not needed. Wave 3d fix: "
           "transcribe_video tool (core/meeting.py) + the video_edit "
           "chain's transcribe-first leg (transcribe -> read_segments -> "
           "silence_cut, core/brain/proof_chains.py, 3a glue). Flipped to "
           "WIRED (Wave 3d): transcribe_video dispatch-proven by the gate; "
           "voice-path test tests/test_wave3d_voice.py. Field-check caveat: "
           "MP4 decode itself cannot be verified on a Linux VM — the "
           "real-Windows field check must prove it with a real MP4."),
    _e("w81-youtube-upload-scope", "audit4", "YouTube API upload "
       "scope can never be granted", "WIRED",
       tools=["enable_youtube_upload"],
       evidence=["core/google_signin.py:connect_youtube_upload"],
       ref="AUDIT-4 D-20-2 (audit 4 part D): "
           "connect_youtube_upload() (core/google_signin.py:321) had "
           "zero callers; every API upload failed pre-flight "
           "'scope-missing'. Wave 3d fix: enable_youtube_upload voice tool "
           "(T2, core/phase20_tools.py::register_all) + the pre-flight "
           "message names the voice command. Flipped to WIRED (Wave 3d): "
           "enable_youtube_upload dispatch-proven by the gate; voice-path "
           "test tests/test_wave3d_voice.py."),
    _e("w82-youtube-studio", "audit4", "Studio edits / channel "
       "management have no voice path", "WIRED",
       tools=["edit_youtube_video", "list_youtube_uploads",
              "delete_youtube_video", "enable_youtube_studio"],
       evidence=["core/youtube_upload.py:edit_youtube_video",
                 "core/youtube_upload.py:delete_youtube_video",
                 "core/youtube_upload.py:list_youtube_uploads",
                 "core/youtube_upload.py:connect_youtube_studio"],
       ref="AUDIT-4 D-20-3 (audit 4 part D): no "
           "videos.update / videos.delete / channel-list — the "
           "20-youtube gate entry over-claimed 'Studio edits' on "
           "upload-only tools (corrected Wave 1: the entry now claims "
           "upload only). Wave 3d fix: youtube.force-ssl scope "
           "(opt-in second consent, R20-YT-2 family) + connect_youtube_studio "
           "in core/youtube_upload.py (google_signin.py is Wave 3c's file) "
           "+ edit/list/delete functions with read-back verify + voice tools "
           "(delete is T3, separately confirmed). Flipped to WIRED (Wave 3d): "
           "all four tools dispatch-proven by the gate; voice-path test "
           "tests/test_wave3d_voice.py."),
    _e("w83-2fa-digits-spoken", "audit4", "Two-code 2FA ambiguity "
       "speaks the digits aloud", "WIRED",
       tools=["read_signin_code"],
       evidence=["core/phase21_tools.py:read_signin_code_handler"],
       ref="AUDIT-4 D-21-1 (audit 4 part D): was KNOWN-GAP — SAFETY: "
           "the ambiguity error embedded both codes in the message "
           "field (core/phase21_tools.py:1819-1824), the field "
           "brains speak. Wave 2 fix: the ambiguity branch names "
           "SENDERS ONLY, never digits (same sender twice asks the "
           "owner to say the code aloud instead); the single-code "
           "path is unchanged (digits in the code field for typing "
           "only, never in message). No-result-in-log re-checked: "
           "audit.write_record logs redacted args only, telemetry "
           "records delivery booleans only, _log_activity logs tool "
           "name + status only — the digits reach no log or "
           "journal. Dispatch-proven by the gate (Part A); "
           "voice-path test tests/test_wave2_safety_voice.py. "
           "Plan row W-83; fixed in Wave 2, before any field check "
           "puts a real code in a real room."),
    _e("w84-remote-screen-read", "audit4", "Remote PC screen saved "
       "but never readable by voice", "WIRED",
       tools=["describe_remote_screen"],
       evidence=["core/phase21_tools.py:describe_remote_screen_handler"],
       ref="AUDIT-4 D-21-8 (audit 4 part D): 'I'll read it' "
           "was promised, a HELD reason was delivered "
           "(core/phase21_tools.py:2060-2075, core/file_qa.py:903-914,"
           "1068). Wave 3d fix (vision-seam shape, reuse-first): the "
           "screen action describes the saved frame immediately through "
           "the Phase 17 vision seam (describe_image — screen bytes and "
           "file bytes are the same input), and describe_remote_screen "
           "re-reads the saved frame on demand. Flipped to WIRED (Wave "
           "3d): describe_remote_screen dispatch-proven by the gate; "
           "voice-path test tests/test_wave3d_voice.py."),
    _e("w85-practice-watch-claim", "audit4", "Practice mode claims "
       "to watch, nothing watches", "WIRED",
       tools=["mastery_practice"],
       evidence=["core/phase22_tools.py:PracticeSession",
                 "core/phase22_tools.py:_ProductionFrameSource"],
       ref="AUDIT-4 D-22-1 (audit 4 part D): was KNOWN-GAP — "
           "PracticeSession.start() started its watch thread only if "
           "frame_source is not None; production passed an empty "
           "inject, so every mark failed 'I saw no change on "
           "screen'. Wave 2 fix: the handler builds a production "
           "frame source from the Phase 12 capture loop "
           "(core/phase22_tools.py:_ProductionFrameSource — lazy "
           "start_capture/latest_frame, reuses a loop a reflex run "
           "already owns, stops only a loop it started), and "
           "start() refuses honestly when no frame source exists "
           "or no usable frame arrives, instead of claiming to "
           "watch. Dispatch-proven by the gate (Part A); voice-path "
           "test tests/test_wave2_safety_voice.py. Plan row W-85; "
           "fixed in Wave 2."),
    _e("w86-mastery-boss-ledger", "audit4", "Boss-fight tables can "
       "never be exercised; ledger is memory-only", "WIRED",
       tools=["mastery_round", "mastery_review"],
       evidence=["core/skills_games.py:start_mastery_round",
                 "core/phase22_tools.py:MASTERY_OPPONENTS",
                 "core/desktop/reflex_loop.py:table_rule_set"],
       ref="AUDIT-4 D-22-2 (audit 4 part D): _REFLEX_GAMES "
           "was only dino/clicker (core/skills_games.py:3051-3055); "
           "_LAST_LEDGER / _LAST_TIMINGS were memory-only. Owner "
           "decision D-86 (wiring-decisions-batch.md): Sekiro / boss "
           "fights (Genichiro, Isshin) are the proof opponents; the "
           "anti-cheat boundary stands. Wave 3d fix: table_rule_set "
           "compiles a moveset table's tells into a rule set (rule id = "
           "tell id, so the ledger carries the table's tell ids) + "
           "start_mastery_round + mastery_round tool + MASTERY_OPPONENTS "
           "registry + ledger persistence to data/phase22-last-ledger.json "
           "(reloaded lazily when memory is empty). Flipped to WIRED "
           "(Wave 3d): mastery_round + mastery_review dispatch-proven by "
           "the gate; voice-path test tests/test_wave3d_voice.py."),
    _e("w87-clicker-page", "audit4", "Adapting clicker has no "
       "shippable page", "WIRED",
       tools=["reflex_game"],
       evidence=["core/skills_games.py:_clicker_page_url",
                 "core/skills_games.py:start_reflex_run"],
       ref="AUDIT-4 D-22-3 (audit 4 part D): the clicker "
           "entry had url: None, test fixture only; nothing could open it "
           "by voice. Wave 3d fix: shippable assets/reflex_clicker.html "
           "(full-window field, dark target on a light background so the "
           "observer can see it, adapting speed, hit-rate display, "
           "measurement hooks) + _clicker_page_url resolver through the "
           "bundled assets root (frozen <exe_dir>/assets, repo assets/ in "
           "dev) + _reflex_open_game opens it in the user's real Chrome. "
           "Flipped to WIRED (Wave 3d): reflex_game dispatch-proven by the "
           "gate; voice-path test tests/test_wave3d_voice.py."),
    _e("w88-missed-approvals-voice", "audit4", "Missed approvals "
       "list has no voice read-back", "WIRED",
       tools=["missed_approvals"],
       evidence=["core/wave4e_voice_tools.py:missed_approvals",
                 "gui/pending_approval.py:list_missed_approvals"],
       ref="AUDIT-4 D-UI-1 (audit 4 part D, still open): the Missed list "
           "exists in Activity (UI P9) but has no voice read-back. Plan "
           "row W-88; closed end to end in Wave 4e: missed_approvals "
           "(core/wave4e_voice_tools.py) reads the missed-approvals "
           "store the GUI owns (gui/pending_approval.py) and lists "
           "them by voice, capped at 5 with the total named, "
           "dispatch-proven by the gate; voice test "
           "tests/test_wave4e_voice.py TestMissedApprovalsVoice. "
           "Note: the plan's P8 exit promised findability in the "
           "GUI only; the voice read-back closes the gap against "
           "the voice-reachability bar, not the plan's letter."),
    _e("w89-boot-voice", "audit4", "boot / show_boot is a QSettings "
       "key only, not a tool", "WIRED", tools=["app_settings"],
       evidence=["core/funnel/tools_handlers_command_url.py:"
                 "_tool_app_settings",
                 "core/app_settings.py:set_setting"],
       ref="AUDIT-4 D-UI-2 (audit 4 part D, still open): show_boot is a "
           "QSettings key (boot/show_boot, gui/boot_screen.py:63) with "
           "no voice surface. Plan row W-89; closed end to end in Wave "
           "4e: show_boot joined the app_settings allowlist "
           "(core/app_settings.py) with aliases ('boot screen', "
           "'startup screen', 'boot overlay', 'startup splash', "
           "'splash screen'), so 'Don't show the boot screen again' "
           "routes through the confirm-gated settings protocol and "
           "writes the same key the boot overlay reads; a "
           "shared-seam bug fixed on the way -- the "
           "permission-word guard matched 'screen' inside 'boot "
           "screen' and refused it as the screen permission, so a "
           "known setting name now wins over that guard in both "
           "the chat and live-voice paths; app_settings "
           "dispatch-proven by the gate; voice test "
           "tests/test_wave4e_voice.py TestBootVoice."),
    _e("ng1-news-voice", "audit5", "\"What's the news?\" has no "
       "voice read-back", "WIRED",
       tools=["get_news_headlines"],
       evidence=["core/wave4e_voice_tools.py:get_news_headlines",
                 "core/home_feeds.py:fetch_news_headlines"],
       ref="AUDIT-5 NG-1 (audit 5 part 2 §3): fetch_news_headlines "
           "(core/home_feeds.py:165, Google News RSS, keyless) is "
           "consumed only by the Home HUD "
           "(gui/window_home_hud.py:2184-2185, limit 3); no tool in "
           "the live 930 has 'news' in its name, and the morning "
           "briefing carries no news. Same shape as W-88 (GUI-only "
           "list -> gap). Closed end to end in the wiring-fix "
           "follow-up: get_news_headlines "
           "(core/wave4e_voice_tools.py) wraps fetch_news_headlines "
           "and reads the headlines by voice, capped at 5 with the "
           "total named, an honest line on a failed or empty fetch; "
           "dispatch-proven by the gate; voice test "
           "tests/test_wave4e_voice.py TestNewsHeadlinesVoice. "
           "Classification note: news is a public web read, so it "
           "is read-only (tool_classification) and an untrusted "
           "producer (tools_gate_taint, the get_weather precedent) "
           "but NOT owner-only (tools_gate _OWNER_ONLY_READS is the "
           "L-24 private-material boundary, and "
           "test_public_reads_stay_free pins get_weather free)."),
    _e("ng3-rights-ledger-list-update", "audit5", "Rights-ledger "
       "list/update have no voice path", "WIRED",
       tools=["creative_rights_list", "creative_rights_update"],
       evidence=["core/creative_dev_social_t2.py:"
                 "creative_rights_list_handler",
                 "core/creative_dev_social_t2.py:"
                 "creative_rights_update_handler",
                 "core/creative_rights_ledger.py:list_assets",
                 "core/creative_rights_ledger.py:update_asset"],
       ref="AUDIT-5 NG-3 (audit 5 part 2, section 3; minor): list_assets "
           "(core/creative_rights_ledger.py:197) and update_asset "
           "(:207) had zero callers anywhere; the voice surface "
           "was add/check only. Same delivery pattern as W-48 (a "
           "populated store with no voice read-back). Closed in "
           "the wiring follow-up fix: creative_rights_list reads "
           "the ledger back by voice, capped at 5 spoken with "
           "the total named (W-88 pattern), empty ledger an "
           "honest empty line; creative_rights_update corrects "
           "one allowlisted field by voice (confirm-gated T2, "
           "write parity with creative_rights_add) — a "
           "correction, never a deletion (PF-3 boundary, no "
           "delete added); unknown fields refused by the leaf "
           "allowlist and the schema enum. Both dispatch-proven "
           "by the gate; voice test "
           "tests/test_wiring_ng3_voice.py RightsLedgerListUpdateTests."),
    _e("w90-docvault", "audit4", "Encrypted paperwork vault "
       "(docvault)", "EXEMPT", reason="owner-decision",
       evidence=["core/docvault.py:store"],
       ref="AUDIT-4 F-4-3 (audit 4 part F, blind-spot hunt): docvault "
           "(core/docvault.py, 323 lines) — store/retrieve for File No, "
           "DOB and paperwork reference values, Fernet+PBKDF2 at rest — "
           "has zero production callers, zero tools, no gate entry. "
           "Owner decision D-90/91 (wiring-decisions-batch.md): STAY "
           "NON-VOICE — by design; spoken retrieval means anyone in the "
           "room hears it, and confirm-gating does not fix that. GUI "
           "path exists. Plan row W-90 closes on this decision, not on "
           "a fix. (Wave 1 deviation from the task text, which said "
           "KNOWN-GAP for all five blind-spot modules: the owner "
           "decision recorded after the task was written says "
           "non-voice.)"),
    _e("w91-tax-vault", "audit4", "Tax-season vault (tax_vault)",
       "EXEMPT", reason="owner-decision",
       evidence=["core/tax_vault.py:organise_vault"],
       ref="AUDIT-4 F-4-4 (audit 4 part F, blind-spot hunt): tax_vault "
           "(core/tax_vault.py, 402 lines) — FY-organised storage + "
           "LOCAL parsing for AIS / 26AS / 16 / P&L documents — has zero "
           "production callers, zero tools, no gate entry. Owner "
           "decision D-90/91 (wiring-decisions-batch.md): STAY "
           "NON-VOICE — by design, same reasoning as docvault. Plan row "
           "W-91 closes on this decision, not on a fix. (Same Wave 1 "
           "deviation note as w90-docvault.)"),
    _e("w92-room-calibration", "audit4", "Room / mic calibration "
       "never runs", "WIRED",
       tools=["calibrate_microphone"],
       evidence=["core/room_calibration.py:calibrate_room",
                 "core/room_calibration.py:RoomProfileStore",
                 "core/wave4f_voice_tools.py:calibrate_microphone"],
       ref="AUDIT-4 F-4-5 (Wave 4f, W-92): calibrate_microphone is "
           "a confirm-gated funnel tool now (T2) — the 20 s sweep + "
           "5 s silence run for this microphone and the profile is "
           "saved (RoomProfileStore). One-shot honesty, recorded in "
           "the tool description: the funnel cannot speak the "
           "prompts before it starts listening, so the brain must "
           "tell the user first (talk 20 s, then quiet 5 s); "
           "near-silence refuses and saves nothing. Dispatch-proven "
           "by the gate; voice proof tests/test_wave4f_voice.py "
           "CalibrateTests (injected capture). The 2 m fan-noise "
           "leg stays a field measurement.",
       owner="Wave 3 coordinator"),
    _e("w93-itinerary-parse", "audit4", "Itinerary parsing from "
       "email has no caller", "WIRED",
       tools=["my_itinerary"],
       evidence=["core/itinerary_parse.py:parse_itinerary_email",
                 "core/itinerary_parse.py:render_itinerary_summary",
                 "core/wave4f_voice_tools.py:my_itinerary"],
       ref="AUDIT-4 F-4-6 (Wave 4f, W-93): my_itinerary is a voice "
           "tool now (T0) over the parser — supplied email text "
           "parses directly, otherwise Gmail is searched for "
           "itinerary / flight / booking / confirmation mail from "
           "the next N days and the result is parsed. Booking "
           "references stay sealed: the spoken summary is built "
           "from fields only and never includes a PNR. "
           "Dispatch-proven by the gate; voice proof "
           "tests/test_wave4f_voice.py ItineraryTests (PNR asserted "
           "absent from the answer).",
       owner="Wave 3 coordinator"),
    _e("w94-relational-memory", "audit4", "Relational memory "
       "overlays have no caller", "WIRED",
       tools=["what_changed_about_me"],
       evidence=["core/social_relational_memory.py:list_turning_points",
                 "core/social_relational_memory.py:current_preferences",
                 "core/wave4f_voice_tools.py:what_changed_about_me"],
       ref="AUDIT-4 F-4-7 (Wave 4f, W-94, owner decision D-94): "
           "the minimal voice READ surface only — "
           "what_changed_about_me reads the turning-points ledger "
           "and the preference evolution (user-told never expires, "
           "inferred expires 90 d after last evidence), with the "
           "transparency sentence per preference. No voice write "
           "or edit exists. Dispatch-proven by the gate; voice "
           "proof tests/test_wave4f_voice.py RelationalMemoryTests.",
       owner="Wave 3 coordinator"),
    # -- Wave 1: merge defect W-96 (M-1), fixed Wave 0 --
    _e("m1-routine-scheduler", "M-1", "routine_scheduler imports "
       "cleanly", "WIRED",
       evidence=["core/brain/routine_scheduler.py:_quarantine_state"],
       ref="Plan W-96 (M-1): merge defect — routine_scheduler.py was "
           "unimportable on main (NameError: Path not defined; the "
           "_quarantine_state -> Path | None annotation evaluates at "
           "def time). Fixed Wave 0 (dcf899f) with one line (from "
           "pathlib import Path). Pin: _quarantine_state exists, which "
           "requires the import. Import covered by "
           "tests/test_gaps26.py + tests/test_mac_phase1_datadir.py."),
]


# ---------------------------------------------------------------------------
# The gate itself
# ---------------------------------------------------------------------------

#: The only states an entry may carry. "GAP" is deliberately
#: absent: an unclassified entry is a failure, not a state.
_STATES = ("WIRED", "EXEMPT", "KNOWN-GAP", "UNVERIFIED")
_EXEMPT_REASONS = ("GUI-only", "deferred", "owner-decision",
                   "doc-only")
_KNOWN_DEADLINES = ("before Phase 16 merges",
                    "triage after Wave 3",
                    "parked until all building done, one pass")
_LOAD_BEARING_IDS = ("12-reflex-entry", "14c-call-person",
                     "10c-resume", "10e-correction")


class PartARegistryTests(unittest.TestCase):
    """Part A: every registered tool is declared, callable, and
    dispatch-reachable. Runs on the Part A results computed once
    in setUpModule (one funnel pass over the whole registry)."""

    def test_declarations_match_registry(self):
        decls = _TOOLS.get_declarations()
        decl_names = [d["name"] for d in decls]
        self.assertEqual(len(decl_names), len(set(decl_names)),
                         "duplicate declarations: %s" % sorted(
                             n for n in set(decl_names)
                             if decl_names.count(n) > 1))
        self.assertEqual(set(decl_names), set(_TOOLS._tools),
                         "declared != registered")
        for decl in decls:
            with self.subTest(tool=decl["name"]):
                self.assertIsInstance(decl.get("description"), str)
                self.assertTrue(decl["description"].strip(),
                                "empty description")
                self.assertIsInstance(decl.get("parameters"), dict)

    def test_every_handler_callable(self):
        bad = [n for n, e in _TOOLS._tools.items()
               if not callable(e.get("handler"))]
        self.assertEqual(bad, [], "non-callable handlers: %s" % bad)

    def test_every_tool_dispatch_reaches_handler(self):
        self.assertEqual(_PART_A_COUNT, len(_TOOLS._tools),
                         "Part A did not cover the whole registry")
        failed = {n: v for n, v in _PART_A.items()
                  if not v[0] or v[1] != "success"}
        self.assertEqual(failed, {},
                         "tools whose dispatch dry-run did not reach "
                         "the handler with a success result: %s"
                         % failed)

    def test_gate_stays_fast(self):
        # MEASURED on this Linux box: ~3 s of dispatch for 783
        # tools (+ ~5 s import, outside this timer). The bound is
        # a guard against future slowness, not a performance bar.
        self.assertLess(_PART_A_ELAPSED_S, 120.0,
                        "Part A dispatch took %.1fs for %d tools"
                        % (_PART_A_ELAPSED_S, _PART_A_COUNT))


class InventoryShapeTests(unittest.TestCase):
    """Part B shape: every entry is well-formed, exactly one
    state, and the load-bearing four carry their deadline."""

    def test_ids_unique_and_states_valid(self):
        ids = [e["id"] for e in CAPABILITIES]
        self.assertEqual(len(ids), len(set(ids)),
                         "duplicate entry ids")
        for entry in CAPABILITIES:
            with self.subTest(entry=entry["id"]):
                self.assertIn(entry["state"], _STATES,
                              "unclassified state (no state is a "
                              "fail -- use WIRED / EXEMPT / "
                              "KNOWN-GAP / UNVERIFIED)")
                self.assertNotEqual(entry["state"], "GAP")
                self.assertTrue(entry["cap"].strip())
                self.assertTrue(entry["ref"].strip(),
                                "every entry needs a plan/audit "
                                "reference")

    def test_state_fields(self):
        for entry in CAPABILITIES:
            with self.subTest(entry=entry["id"]):
                state = entry["state"]
                if state == "WIRED":
                    self.assertTrue(entry["tools"] or entry["evidence"],
                                    "WIRED needs tools or evidence")
                elif state == "EXEMPT":
                    self.assertIn(entry["reason"], _EXEMPT_REASONS,
                                  "EXEMPT needs a reason")
                    self.assertTrue(entry["ref"].strip(),
                                    "EXEMPT needs a plan/audit ref")
                elif state == "KNOWN-GAP":
                    self.assertIn(entry["deadline"], _KNOWN_DEADLINES,
                                  "KNOWN-GAP needs a recognised "
                                  "deadline")
                    self.assertTrue(entry["owner"].strip(),
                                    "KNOWN-GAP needs an owner")
                elif state == "UNVERIFIED":
                    self.assertTrue(entry["question"].strip(),
                                    "UNVERIFIED needs the exact "
                                    "question")

    def test_load_bearing_four_wired(self):
        # The four load-bearing gaps, wired one by one by the
        # Wave 3 load-bearing fix-up (2026-12-05). Each entry
        # flips to WIRED in the commit that wires it; the
        # deadline + owner stay as the provenance of the order
        # that wired it. Wired so far: 12-reflex-entry,
        # 14c-call-person, 10c-resume, 10e-correction.
        expected = {
            "12-reflex-entry": "WIRED",
            "14c-call-person": "WIRED",
            "10c-resume": "WIRED",
            "10e-correction": "WIRED",
        }
        by_id = {e["id"]: e for e in CAPABILITIES}
        for cap_id, want in expected.items():
            with self.subTest(entry=cap_id):
                entry = by_id.get(cap_id)
                self.assertIsNotNone(entry, "load-bearing entry "
                                            "missing from inventory")
                self.assertEqual(entry["state"], want)
                self.assertEqual(entry["deadline"],
                                 "before Phase 16 merges")
                self.assertEqual(entry["owner"],
                                 "Wave 3 load-bearing fix-up")

    # 1e(b) (Wave 1): test_calendar_deadlines_never_past was deleted
    # here. It asserted nothing: every deadline is a milestone
    # string ("before Phase 16 merges", "triage after Wave 3",
    # "parked until all building done, one pass"), so
    # datetime.date.fromisoformat raised ValueError on every entry
    # and the loop `continue`d past all of them. Milestone
    # deadlines are coordinator-owned, not test-enforced; the
    # Phase-16 trigger test enforces the one milestone with a
    # mechanical meaning, and
    # test_wired_deadlines_are_met_milestones forbids open deadlines
    # on WIRED entries. Do not re-add a calendar-deadline test
    # without a parseable deadline form (an ISO date or a named
    # milestone with a tree marker).

    def test_phase16_trigger(self):
        # D8 (Wave 1, item 1e(e)): this trigger is STATE-based,
        # not order-based -- it checks the entries' current states
        # whenever it runs. It could not have blocked the historical
        # Phase 16 merge (it did not exist then, and a state check
        # cannot prove what was true at merge time); it guards
        # future regressions only. Do not claim it blocked a
        # historical merge it could not have blocked.
        # The "before Phase 16 merges" deadline, enforced
        # mechanically: the moment any Phase 16 entry flips to
        # WIRED (Phase 16 work landing), the four load-bearing
        # entries must already be WIRED.
        by_id = {e["id"]: e for e in CAPABILITIES}
        phase16_landing = any(
            e["phase"].startswith("16") and e["state"] == "WIRED"
            for e in CAPABILITIES)
        if not phase16_landing:
            return
        still_gaps = [cap_id for cap_id in _LOAD_BEARING_IDS
                      if by_id[cap_id]["state"] != "WIRED"]
        self.assertEqual(
            still_gaps, [],
            "Phase 16 work is landing while load-bearing gaps are "
            "still open: %s -- wire them first (deadline: before "
            "Phase 16 merges)" % still_gaps)


#: Milestones a WIRED entry may still name as provenance (D9, Wave 1
#: item 1e(f)). A deadline string outside this tuple on a WIRED entry
#: is an open triage deadline and fails
#: test_wired_deadlines_are_met_milestones.
_MET_MILESTONES = ("before Phase 16 merges",)

class WiredEntryTests(unittest.TestCase):
    """Every WIRED entry's voice path holds: its tools are
    dispatch-proven by Part A, its evidence symbols exist."""

    def test_wired_tools_dispatch_proven(self):
        for entry in CAPABILITIES:
            if entry["state"] != "WIRED":
                continue
            for name in entry["tools"]:
                with self.subTest(entry=entry["id"], tool=name):
                    self.assertIn(name, _TOOLS._tools,
                                  "WIRED entry names unregistered "
                                  "tool %r" % name)
                    reached, status, kind, message = _PART_A[name]
                    self.assertTrue(
                        reached and status == "success",
                        "WIRED tool %r did not dispatch-prove "
                        "(reached=%s status=%s kind=%s message=%s)"
                        % (name, reached, status, kind, message))

    def test_wired_evidence_present(self):
        for entry in CAPABILITIES:
            if entry["state"] != "WIRED":
                continue
            for spec in entry["evidence"]:
                with self.subTest(entry=entry["id"], evidence=spec):
                    self.assertTrue(
                        _evidence_present(spec),
                        "WIRED evidence missing: %r (file or symbol "
                        "not in the tree)" % spec)


    def test_wired_deadlines_are_met_milestones(self):
        """D9 (Wave 1, plan §3 item 1e(f)): a WIRED entry must not carry
        an open triage deadline. The only deadline a WIRED entry may
        carry is a milestone that has already passed -- recorded here
        as provenance, not as work owed. Any other deadline string on
        a WIRED entry fails, and every entry carrying a met-milestone
        deadline must itself be WIRED (the milestone is met only if
        the work it named is done)."""
        problems = []
        for entry in CAPABILITIES:
            deadline = (entry.get("deadline") or "").strip()
            if entry["state"] == "WIRED" and deadline \
                    and deadline not in _MET_MILESTONES:
                problems.append("%s: WIRED with open deadline %r"
                                % (entry["id"], deadline))
            if deadline in _MET_MILESTONES and entry["state"] != "WIRED":
                problems.append("%s: carries met milestone %r but is %s"
                                % (entry["id"], deadline, entry["state"]))
        self.assertEqual(problems, [], "\n".join(problems))

class CoverageTests(unittest.TestCase):
    """No tool without an inventory entry; no new capability
    without an entry; a wired gap cannot sit unflipped."""

    def test_every_registered_tool_has_inventory_entry(self):
        named = {name for e in CAPABILITIES for name in e["tools"]}
        uncovered = sorted(set(_TOOLS._tools) - named
                           - set(BASELINE_TOOLS))
        self.assertEqual(
            uncovered, [],
            "registered tools with no inventory entry and not in "
            "the pinned baseline (Wave 1 re-pin, 862 names) -- add a capability entry for "
            "each (or flip an existing entry): %s" % uncovered)

    def test_wired_and_exempt_tools_exist(self):
        for entry in CAPABILITIES:
            if entry["state"] not in ("WIRED", "EXEMPT"):
                continue
            for name in entry["tools"]:
                with self.subTest(entry=entry["id"], tool=name):
                    self.assertIn(
                        name, _TOOLS._tools,
                        "%s entry names unregistered tool %r"
                        % (entry["state"], name))

    def test_known_gap_flip_signal(self):
        # A KNOWN-GAP whose named tools are ALL dispatch-proven is
        # wired now: flip it to WIRED instead of leaving the gap
        # listed. A KNOWN-GAP whose named evidence symbol IS the
        # handler of a dispatch-proven tool is wired the same way:
        # the pin names the live voice path, not the missing piece.
        # (Entries like 14f-undo deliberately list no tools because
        # their gap is not the tool; their evidence pins name the
        # library seam instead, which is why the signal cannot
        # false-fire on them -- a pin that IS a tool handler fails.)
        # Every KNOWN-GAP evidence pin must also name a real symbol
        # under the tightened rule (module/class-level def, class or
        # assignment -- never a function-body local); a stale pin
        # fails here instead of passing silently. The test asserts
        # it checked at least one pin, so it cannot go dead again
        # the way the old tools-only version did (all 33 KNOWN-GAP
        # entries listed zero tools).
        checked_pins = 0
        for entry in CAPABILITIES:
            if entry["state"] != "KNOWN-GAP":
                continue
            with self.subTest(entry=entry["id"]):
                proven = [n for n in entry["tools"]
                          if n in _PART_A
                          and _PART_A[n][0]
                          and _PART_A[n][1] == "success"]
                if entry["tools"] and len(proven) == len(entry["tools"]):
                    self.fail(
                        "KNOWN-GAP %r is wired now (all named tools "
                        "dispatch-proven: %s) -- flip it to WIRED"
                        % (entry["id"], entry["tools"]))
                for spec in entry["evidence"]:
                    checked_pins += 1
                    rel, name = spec.split(":", 1)
                    self.assertTrue(
                        _evidence_present(spec),
                        "KNOWN-GAP %r has a stale evidence pin %r "
                        "(symbol not in the tree under the tightened "
                        "rule) -- re-pin or drop it"
                        % (entry["id"], spec))
                    handler_tool = _handler_tool_for(rel, name)
                    if (handler_tool is not None
                            and handler_tool in _PART_A
                            and _PART_A[handler_tool][0]
                            and _PART_A[handler_tool][1] == "success"):
                        self.fail(
                            "KNOWN-GAP %r names evidence %r, which is "
                            "the handler of dispatch-proven tool %r -- "
                            "the gap is wired; flip it to WIRED"
                            % (entry["id"], spec, handler_tool))
        self.assertGreater(checked_pins, 0,
                           "flip-signal checked zero evidence pins -- "
                           "the test is dead again")


class TreeCoverageTests(unittest.TestCase):
    """Wave 1 (plan §3 item 1a): the guard must see the tree, not just
    the registry. A library-only module with no caller and no entry
    used to pass the gate silently (audit 4 part F blind spot)."""

    def test_module_census_no_orphan_capability(self):
        mods, _edges, reached = _tree_census()
        # The census must not pass vacuously on a shrunken tree.
        self.assertGreater(len(mods), 1000,
                           "census enumerated only %d modules" % len(mods))
        # Unparsable files shrink coverage silently -- fail loudly.
        self.assertEqual(sorted(_CENSUS_UNPARSABLE), [],
                         "files the census could not parse: %s"
                         % sorted(_CENSUS_UNPARSABLE))
        named = _entry_named_modules(mods)
        uncovered = sorted(
            mod for mod in mods
            if mod not in reached and mod not in named
            and mod not in INTERNAL_ONLY)
        self.assertEqual(uncovered, [],
                         "modules with no entry, no caller and no "
                         "allowlist reason: %s" % uncovered[:50])
        # The allowlist is reviewed data, not a hiding place: every
        # entry must be a real module, must not also be entry-covered,
        # and must still be unreached (a module that gains a caller
        # leaves the allowlist instead of sitting on it).
        stale = sorted(m for m in INTERNAL_ONLY if m not in mods)
        self.assertEqual(stale, [],
                         "INTERNAL_ONLY names unknown modules: %s" % stale)
        double_covered = sorted(m for m in INTERNAL_ONLY if m in named)
        self.assertEqual(double_covered, [],
                         "INTERNAL_ONLY modules also named by an entry: "
                         "%s" % double_covered)
        now_reached = sorted(m for m in INTERNAL_ONLY if m in reached)
        self.assertEqual(now_reached, [],
                         "INTERNAL_ONLY modules now reached by a caller "
                         "-- remove them from the allowlist: %s"
                         % now_reached)
        # The five blind-spot modules that motivated this test.
        missing = [m for m in _BLIND_SPOT_MODULES if m not in named]
        self.assertEqual(missing, [],
                         "blind-spot modules without a gate entry: %s"
                         % missing)

    def test_audit_gaps_all_have_entries(self):
        by_id = {}
        for entry in CAPABILITIES:
            self.assertNotIn(entry["id"], by_id,
                             "duplicate gate entry id: %s" % entry["id"])
            by_id[entry["id"]] = entry
        expected_ids = {
            "audit2": {str(i) for i in range(1, 51)},
            "audit3": ({"B%02d" % i for i in range(1, 26)}
                       | {"C%02d" % i for i in range(1, 9)}
                       | {"M%02d" % i for i in range(1, 19)}),
            "plan": {"W-%02d" % i for i in range(1, 97)},
            "audit4": {"C-16c-1", "C-16c-2", "C-17.2-1", "C-17.3-1",
                       "C-17.4-1", "D-20-1", "D-20-2", "D-20-3",
                       "D-21-1", "D-21-8", "D-22-1", "D-22-2", "D-22-3",
                       "D-UI-1", "D-UI-2",
                       "F-4-1", "F-4-2", "F-4-3", "F-4-4", "F-4-5",
                       "F-4-6", "F-4-7"},
            "audit5": {"NG-1", "NG-2", "NG-3"},
            "sec5": {"casa-route-d", "homepage-privacy-urls", "quota-test",
                     "first-voice-turn", "u-mac-1"},
        }
        seen: dict[str, set] = {source: set() for source in expected_ids}
        problems = []
        for source, gap_id, entry_id, state, note in AUDIT_GAP_COVERAGE:
            seen.setdefault(source, set()).add(gap_id)
            if entry_id is None:
                if not note:
                    problems.append(
                        "%s %s: no entry and no out-of-scope reason"
                        % (source, gap_id))
                continue
            entry = by_id.get(entry_id)
            if entry is None:
                problems.append("%s %s: entry %s does not exist"
                                % (source, gap_id, entry_id))
            elif state is not None and entry["state"] != state:
                problems.append(
                    "%s %s: entry %s is %s, expected %s"
                    % (source, gap_id, entry_id, entry["state"], state))
        for source, ids in expected_ids.items():
            missing = sorted(ids - seen.get(source, set()))
            if missing:
                problems.append("%s: gaps with no coverage row: %s"
                                % (source, missing))
            extra = sorted(seen.get(source, set()) - ids)
            if extra:
                problems.append("%s: coverage rows for unknown gaps: %s"
                                % (source, extra))
        self.assertEqual(problems, [],
                         "audit gaps without a gate entry:\n"
                         + "\n".join(problems))

class InventorySummaryTests(unittest.TestCase):
    """Visibility, not a pin: counts are printed, never asserted,
    so flipping KNOWN-GAP to WIRED can never fail the gate."""

    def test_print_inventory_summary(self):
        counts: dict[str, int] = {}
        for entry in CAPABILITIES:
            counts[entry["state"]] = counts.get(entry["state"], 0) + 1
        print("\n[voice-wiring-gate] registry=%d dispatch-proven=%d "
              "dispatch=%.1fs entries=%d "
              "WIRED=%d EXEMPT=%d KNOWN-GAP=%d UNVERIFIED=%d"
              % (_PART_A_COUNT,
                 sum(1 for v in _PART_A.values()
                     if v[0] and v[1] == "success"),
                 _PART_A_ELAPSED_S, len(CAPABILITIES),
                 counts.get("WIRED", 0), counts.get("EXEMPT", 0),
                 counts.get("KNOWN-GAP", 0),
                 counts.get("UNVERIFIED", 0)))
        for entry in CAPABILITIES:
            if entry["state"] == "KNOWN-GAP":
                print("[voice-wiring-gate] KNOWN-GAP %s [%s] %s "
                      "(deadline: %s; owner: %s)"
                      % (entry["id"], entry["phase"], entry["cap"],
                         entry["deadline"], entry["owner"]))
        for entry in CAPABILITIES:
            if entry["state"] == "UNVERIFIED":
                print("[voice-wiring-gate] UNVERIFIED %s [%s] %s: %s"
                      % (entry["id"], entry["phase"], entry["cap"],
                         entry["question"]))


if __name__ == "__main__":
    unittest.main()
