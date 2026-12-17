"""Wave 3a (wiring fix pass) — proof-chain voice entries.

The Phase 13 proofs (W-09–W-12) and the 10f non-game chains (W-35)
existed only as library code in ``core/brain/proof_chains.py`` with
zero production callers. This module is their voice entry: five
funnel tools, all T2 (confirm-gated — they write files, run
commands, or run test suites), each one a thin handler over the
production callers in ``proof_chains``:

* ``research_writeup`` — run the research live_chain profile:
  ledger -> validate -> write -> re-read, so ``[Sn]`` markers come
  from the ledger, never hand-typed.
* ``write_spreadsheet`` — build the budget model, write the real
  ``.xlsx`` (formulas as strings), then verify it against a REAL
  calc engine (LibreOffice headless recalc on this machine; on a
  PC without one the tool says so instead of claiming a pass).
* ``fix_failing_test`` — reproduce-first / minimal-diff /
  neighbour-suite gates in production, plus a ``chain`` action
  that runs the whole bugfix profile (reproduce -> fix -> verify).
* ``booking_trail`` — the confirmation trail: options as read,
  money confirms, pay-page / charged amounts, rendered trail.
  Payment itself stays the user's hands by design — this tool
  never pays, it only records what was confirmed and checks the
  amounts agree.
* ``run_proof_chain`` — the four 10f non-game chains (fusion,
  video_edit, daw, migration) as live_chain profiles. The video
  chain starts from keep_ranges the brain derived from a
  transcript; the transcribe step is W-80's (Wave 3d).
"""

from __future__ import annotations

import json
from pathlib import Path

from .brain import proof_chains as pc

__all__ = [
    "research_writeup_handler",
    "write_spreadsheet_handler",
    "fix_failing_test_handler",
    "booking_trail_handler",
    "run_proof_chain_handler",
    "register_all",
]


# ---------------------------------------------------------------------------
# Booking trail store (W-12). In-memory per process, keyed by trail id;
# the rendered trail text is the deliverable, returned by `show`.
# ---------------------------------------------------------------------------

_TRAILS: dict[str, dict] = {}
_TRAILS_MAX = 32


def _error(message: str) -> str:
    return message


def _stop_check(cancel_token):
    def check():
        if cancel_token is not None and getattr(
                cancel_token, "cancelled", False):
            return True
        try:
            from .funnel.kill_chain import is_stopped
            return bool(is_stopped())
        except Exception:
            return False
    return check


def _chain_report(result: dict) -> str:
    names = [str(entry.get("detail") or entry.get("name") or "")
             for entry in result.get("step_results") or []]
    done = [name for name in names if name]
    latency = result.get("latency_ms")
    parts = []
    if done:
        parts.append("steps run: " + "; ".join(done))
    if isinstance(latency, (int, float)):
        parts.append(f"chain latency {latency:.0f} ms")
    return " (" + "; ".join(parts) + ")" if parts else ""


# ---------------------------------------------------------------------------
# W-09 — research_writeup
# ---------------------------------------------------------------------------

def research_writeup_handler(topic: str = "", sources=None,
                             claims=None, output_path: str = "",
                             job_folder: str = "",
                             cancel_token=None) -> str:
    """Research X and write it up — the write-up's ``[Sn]`` markers
    come from the citation ledger, never hand-typed."""
    if not (topic or "").strip():
        return _error("I need a topic to research.")
    if not (output_path or "").strip():
        return _error("I need somewhere to write the write-up — "
                      "name the output file.")
    try:
        result = pc.run_proof_chain("research", {
            "topic": topic, "sources": sources or [],
            "claims": claims or [], "output_path": output_path,
            "job_folder": job_folder or "research",
        }, stop_check=_stop_check(cancel_token))
    except ValueError as exc:
        return _error(str(exc))
    if result["status"] != "completed":
        return _error(
            "I stopped the write-up after "
            f"{result['steps_completed']} steps: "
            + (result["reason"] or "the chain halted")
            + _chain_report(result))
    ledger = result["state"].get("ledger") or {}
    return (
        f"Wrote the write-up to {output_path} — "
        f"{ledger.get('claim_count', 0)} claims, "
        f"{len(ledger.get('source_ids', []))} sources, every [Sn] "
        "marker traced to the ledger and re-read from the file."
        + _chain_report(result))


# ---------------------------------------------------------------------------
# W-10 — write_spreadsheet
# ---------------------------------------------------------------------------

def write_spreadsheet_handler(path: str = "", months=None,
                              income=None, outgoings=None) -> str:
    """Make a budget spreadsheet — a real .xlsx with formulas that
    compute, verified against a real calc engine when one is
    installed."""
    if not (path or "").strip():
        return _error("I need somewhere to write the spreadsheet - "
                      "name the .xlsx file.")
    suffix = Path(str(path).strip()).suffix.lower()
    if suffix != ".xlsx":
        return _error(
            "I can only write a spreadsheet as .xlsx - %s is not a "
            "spreadsheet file name I can write, so nothing was "
            "written. A macro or template name (.xlsm/.xltx) would "
            "hold the wrong package type and Excel would refuse it."
            % (suffix or "a name with no extension"))
    stem = Path(str(path).strip()).stem
    if stem.upper() in ("CON", "PRN", "AUX", "NUL") or (
            len(stem) == 4 and stem[:3].upper() in ("COM", "LPT")
            and stem[3].isdigit()):
        return _error(
            "%s is a reserved Windows device name - name the "
            "spreadsheet something else, so nothing was written."
            % stem)
    if Path(str(path).strip()).is_dir():
        return _error("that path is a folder, not a file name - "
                      "nothing was written.")
    if not all(isinstance(v, (list, tuple))
               for v in (months, income, outgoings)
               if v is not None):
        return _error("the months, income and outgoings must each "
                      "be a list, one entry per month")
    try:
        months = list(months or [])
        raw_income = list(income or [])
        raw_outgoings = list(outgoings or [])
        if any(isinstance(v, bool) for v in raw_income + raw_outgoings):
            raise ValueError("boolean")

        def _amount(value):
            if isinstance(value, str):
                text = value.strip().replace(",", "")
                return float(text)
            return float(value)

        income = [_amount(v) for v in raw_income]
        outgoings = [_amount(v) for v in raw_outgoings]
    except (TypeError, ValueError, OverflowError):
        return _error("the months, income and outgoings must be "
                      "numbers I can read")
    if not months:
        return _error("I need at least one month to build a budget.")
    try:
        model = pc.build_budget_model(months, income, outgoings)
    except ValueError as exc:
        return _error(str(exc))
    replaced = Path(str(path).strip()).exists()
    try:
        written = pc.write_workbook(path, model)
        formulas = pc.workbook_formula_strings(written)
    except (OSError, ValueError) as exc:
        return _error(
            "I could not write the spreadsheet to %s (%s) - "
            "nothing was written." % (
                str(path)[:120],
                str(exc).strip() or type(exc).__name__))
    expected = pc.expected_values(model)
    n = len(months)
    total_row = n + 2
    want_formulas = {
        f"B{total_row}": model["formulas"]["total_income"],
        f"C{total_row}": model["formulas"]["total_outgoings"],
        f"D{total_row}": model["formulas"]["closing_balance"],
    }
    missing = [cell for cell, formula in want_formulas.items()
               if formulas.get(cell) != formula]
    if missing:
        return _error(
            "I wrote the workbook but the totals-row formulas are "
            "missing at " + ", ".join(missing) + " — I am not "
            "claiming it is a working spreadsheet.")

    def _money(value):
        text = f"{float(value):,.2f}"
        return text.rstrip("0").rstrip(".") if "." in text else text

    lead = (f"Wrote {written}: {n} "
            f"{'month' if n == 1 else 'months'}, total income "
            f"{_money(expected['total_income'])}, total outgoings "
            f"{_money(expected['total_outgoings'])}, closing balance "
            f"{_money(expected['closing_balance'])}")
    if replaced:
        lead += " (replacing the file that was already there)"
    engine = pc.libreoffice_engine_values(written, model)
    if not engine.get("ok"):
        return (
            lead + ". The formulas are in "
            "the file, but I could not verify they compute — "
            + engine.get("reason", "no calc engine ran")
            + ". Treat the totals as unproven until Excel or "
              "LibreOffice opens it.")
    problems = pc.verify_workbook(written, model, engine["computed"])
    if problems:
        return _error(
            "The calc engine disagrees with the spreadsheet: "
            + "; ".join(problems))
    return (
        lead + " — verified: a real calc "
        "engine computed the same totals.")


# ---------------------------------------------------------------------------
# W-11 — fix_failing_test
# ---------------------------------------------------------------------------

def fix_failing_test_handler(action: str = "reproduce", test: str = "",
                             repo_path: str = "", test_file: str = "",
                             suspect_files=None, before_failures=None,
                             fixed_path: str = "",
                             fixed_content: str = "",
                             cancel_token=None) -> str:
    """Fix the failing test in this repo — reproduce-first, minimal
    diff, neighbour suite compared, reported.

    action 'reproduce' runs the test and captures the failure plus
    the neighbour suite's failure set. action 'verify_fix' diffs
    the repo, re-runs, and compares. action 'chain' runs the whole
    bugfix profile (reproduce -> apply the supplied fix -> verify)
    as one live_chain turn.
    """
    verb = (action or "").strip().lower()
    if verb == "chain":
        if not (fixed_path or "").strip():
            return _error("to run the fix chain I need the file the "
                          "fix goes into (fixed_path) and the fixed "
                          "content.")
        try:
            result = pc.run_proof_chain("bugfix", {
                "test": test, "repo_path": repo_path,
                "test_file": test_file or "",
                "suspect_files": suspect_files or [],
                "fixed_path": fixed_path,
                "fixed_content": fixed_content or "",
            }, stop_check=_stop_check(cancel_token))
        except ValueError as exc:
            return _error(str(exc))
        if result["status"] != "completed":
            return _error(
                "I stopped the fix chain after "
                f"{result['steps_completed']} steps: "
                + (result["reason"] or "the chain halted")
                + _chain_report(result))
        verification = result["state"].get("verification") or {}
        return (
            f"Fixed {test}: reproduced first, applied the fix, "
            "verified it — the diff stayed minimal and the "
            "neighbour suite shows no new failures."
            + _chain_report(result))
    if verb == "reproduce":
        outcome = pc.reproduce_test(test, repo_path,
                                    test_file or None)
        if not outcome.get("ok"):
            return _error(outcome.get("reason", "could not reproduce"))
        failure = outcome["failure"]
        assertion = failure.get("assertion") or {}
        return (
            f"Reproduced {outcome['test']} ({outcome['runner']}): "
            + (f"{assertion.get('left', '')} "
               f"{assertion.get('op', '')} "
               f"{assertion.get('right', '')}. " if assertion else "")
            + f"Neighbour suite failures before the fix: "
              f"{len(outcome['before_failures'])}.")
    if verb == "verify_fix":
        outcome = pc.verify_test_fix(test, repo_path,
                                     test_file or None, suspect_files,
                                     before_failures)
        if not outcome.get("ok"):
            return _error(outcome.get("reason", "the fix did not hold")
                          + (f" — offending files: "
                             f"{', '.join(outcome['offending_files'])}"
                             if outcome.get("offending_files") else "")
                          + (f" — new failures: "
                             f"{', '.join(outcome['new_failures'])}"
                             if outcome.get("new_failures") else ""))
        return (
            f"Verified {test}: fixed, the diff stayed minimal, and "
            "the neighbour suite shows no new failures.")
    return _error(f"unknown action {action!r} — reproduce, verify_fix "
                  "or chain")


# ---------------------------------------------------------------------------
# W-12 — booking_trail
# ---------------------------------------------------------------------------

def booking_trail_handler(action: str = "show", trail_id: str = "",
                          request=None, option=None, confirm=None,
                          pay_page_total=None, charged_amount=None,
                          order_ref: str = "") -> str:
    """The booking confirmation trail. Payment stays the user's
    hands — this tool only records what was read and confirmed,
    and checks the amounts agree."""
    verb = (action or "").strip().lower()
    trail_id = (trail_id or "").strip() or "booking"
    if verb == "start":
        if not isinstance(request, dict):
            return _error("to start a trail I need the request as "
                          "stated (what, where, when).")
        _TRAILS.pop(trail_id, None)
        _TRAILS[trail_id] = pc.new_booking_trail(
            request, job_folder=f"booking-{trail_id}")
        while len(_TRAILS) > _TRAILS_MAX:
            _TRAILS.pop(next(iter(_TRAILS)))
        return (f"Started the booking trail {trail_id} — I will "
                "record every price I read and every amount you "
                "confirm, and check they agree.")
    trail = _TRAILS.get(trail_id)
    if trail is None:
        return _error(f"no booking trail {trail_id} — start one first")
    if verb == "record_option":
        if not isinstance(option, dict):
            return _error("to record an option I need its price, "
                          "payee, terms and URL.")
        pc.record_option(trail, option.get("price"),
                         option.get("payee", ""),
                         option.get("terms", ""), option.get("url", ""),
                         option.get("at", ""))
        return (f"Recorded the option: {option.get('price')} from "
                f"{option.get('payee', '')}.")
    if verb == "record_confirm":
        if not isinstance(confirm, dict):
            return _error("to record a confirm I need the amount, "
                          "the payee and your exact yes.")
        pc.record_confirm(trail, confirm.get("request_id", ""),
                          confirm.get("amount"),
                          confirm.get("payee", ""),
                          confirm.get("user_yes", ""),
                          confirm.get("at", ""))
        return (f"Recorded your confirm: {confirm.get('amount')} to "
                f"{confirm.get('payee', '')}.")
    if verb == "record_amounts":
        if pay_page_total is not None:
            trail["pay_page_total"] = pay_page_total
        if charged_amount is not None:
            trail["charged_amount"] = charged_amount
        if order_ref:
            trail["order_ref"] = order_ref
        problems = pc.amounts_agree(trail)
        if problems:
            return _error("HALT — the amounts do not agree: "
                          + "; ".join(problems))
        return "Recorded the amounts — they agree with the confirm."
    if verb == "show":
        problems = pc.amounts_agree(trail)
        rendered = pc.render_booking_trail(trail)
        if problems:
            return _error("HALT — the amounts do not agree: "
                          + "; ".join(problems)
                          + "\n" + rendered)
        return rendered + "\nAmounts agree."
    return _error(f"unknown action {action!r} — start, record_option, "
                  "record_confirm, record_amounts or show")


# ---------------------------------------------------------------------------
# W-35 — run_proof_chain
# ---------------------------------------------------------------------------

_CHAIN_BLURBS = {
    "fusion": "the Fusion part",
    "video_edit": "the video edit",
    "daw": "the DAW track",
    "migration": "the PC migration",
}


def run_proof_chain_handler(chain: str = "", inputs=None,
                            work_dir: str = "",
                            cancel_token=None) -> str:
    """Run one of the four non-game proof chains end to end —
    Fusion, video edit, DAW track, or PC migration — as a
    live_chain turn: every step verified before the next runs,
    a failed step halts honestly, three failed fixes and the
    chain asks you instead of looping forever."""
    chain_id = (chain or "").strip()
    if chain_id not in _CHAIN_BLURBS:
        return _error(
            f"unknown chain {chain_id!r} — the chains are: "
            + ", ".join(sorted(_CHAIN_BLURBS)))
    if not isinstance(inputs, dict):
        return _error("a chain needs its inputs as a dict")
    state_inputs = dict(inputs)
    if work_dir:
        state_inputs.setdefault("work_dir", work_dir)
    try:
        result = pc.run_proof_chain(
            chain_id, state_inputs,
            stop_check=_stop_check(cancel_token))
    except ValueError as exc:
        return _error(str(exc))
    if result["status"] != "completed":
        return _error(
            f"The {_CHAIN_BLURBS.get(chain_id, chain_id)} chain "
            f"stopped after {result['steps_completed']} steps: "
            + (result["reason"] or "the chain halted")
            + _chain_report(result))
    return (
        f"The {_CHAIN_BLURBS.get(chain_id, chain_id)} chain ran end "
        f"to end — {result['steps_completed']} steps, every step "
        "verified before the next ran."
        + _chain_report(result))


# ---------------------------------------------------------------------------
# Registration (the phase17/20/21/22 coordinator pattern: the module
# owns its catalogue via register_all; the funnel wires it in).
# ---------------------------------------------------------------------------

def register_all(registry) -> None:
    """Register the five proof-chain tools. All T2 (confirm-gated)
    — they write files, run commands, or run test suites."""
    registry.register(
        name="research_writeup",
        description="Research a topic and write it up with sourced claims: every [Sn] marker comes from a citation ledger built from the sources you collected, never hand-typed — the write-up is re-read after writing and every marker is checked against the ledger. Give the topic, the collected sources (kind, locator, text) and the claims (text plus the source ids that support them), and where to write the document. This asks first.",
        parameters={"type": "object", "properties": {
            "topic": {"type": "string",
                      "description": "The research topic"},
            "sources": {"type": "array",
                        "items": {"type": "object"},
                        "description": "Collected sources: each with kind (web, document, file, screen), locator (URL or path) and text"},
            "claims": {"type": "array",
                       "items": {"type": "object"},
                       "description": "Claims drawn from the sources: each with text and source_ids (the [Sn] ids that support it)"},
            "output_path": {"type": "string",
                            "description": "Where to write the sourced write-up"},
            "job_folder": {"type": "string",
                           "description": "Job folder name for the ledger (default: research)"},
        }, "required": ["topic", "sources", "claims", "output_path"]},
        handler=research_writeup_handler,
    )
    registry.register(
        name="write_spreadsheet",
        description="Make a budget spreadsheet: a real .xlsx with formulas that compute — income, outgoings and running balance per month, totals row, and a chart — verified by re-reading the file and, when a calc engine is installed, by having it recalculate the totals. If no engine is installed the tool says so plainly instead of claiming the totals are proven. This asks first.",
        parameters={"type": "object", "properties": {
            "path": {"type": "string",
                     "description": "Where to write the .xlsx file"},
            "months": {"type": "array", "items": {"type": "string"},
                       "description": "Month labels, one per row"},
            "income": {"type": "array", "items": {"type": "number"},
                       "description": "Income per month, same order as months"},
            "outgoings": {"type": "array", "items": {"type": "number"},
                          "description": "Outgoings per month, same order as months"},
        }, "required": ["path", "months", "income", "outgoings"]},
        handler=write_spreadsheet_handler,
    )
    registry.register(
        name="fix_failing_test",
        description="Fix the failing test in this repo — reproduce-first, minimal diff, neighbour suite compared. action 'reproduce' runs the test and captures the failure plus the neighbour suite's failure set before any fix; 'verify_fix' diffs the repo (the diff must touch only the suspect files), re-runs, and compares failure sets; 'chain' runs the whole bugfix profile (reproduce, apply the supplied fix, verify) as one live_chain turn. A test that passes on reproduce is reported as no bug, never fixed. This asks first.",
        parameters={"type": "object", "properties": {
            "action": {"type": "string",
                       "description": "reproduce, verify_fix or chain"},
            "test": {"type": "string",
                     "description": "The failing test id (pytest form test_file.py::Class::test_name, or dotted form)"},
            "repo_path": {"type": "string",
                          "description": "The repo the test lives in"},
            "test_file": {"type": "string",
                          "description": "The test file (default: derived from the test id)"},
            "suspect_files": {"type": "array",
                              "items": {"type": "string"},
                              "description": "For verify_fix/chain: the only files the fix may touch"},
            "before_failures": {"type": "array",
                                "items": {"type": "string"},
                                "description": "For verify_fix: the neighbour failure set reproduce captured"},
            "fixed_path": {"type": "string",
                           "description": "For chain: the file the fix goes into"},
            "fixed_content": {"type": "string",
                              "description": "For chain: the fixed file content"},
        }, "required": ["action", "test", "repo_path"]},
        handler=fix_failing_test_handler,
    )
    registry.register(
        name="booking_trail",
        description="The booking confirmation trail: start a trail for a booking request, record every price read (option), record every money confirm (amount, payee, your exact yes), record the pay-page total and charged amount, and show the trail — the amounts must agree at every step, and any disagreement halts instead of proceeding. Payment itself always stays your hands: this records and checks, it never pays. This asks first.",
        parameters={"type": "object", "properties": {
            "action": {"type": "string",
                       "description": "start, record_option, record_confirm, record_amounts or show"},
            "trail_id": {"type": "string",
                         "description": "The trail to work on (default: booking)"},
            "request": {"type": "object",
                        "description": "For start: the request as stated (what, where, when)"},
            "option": {"type": "object",
                       "description": "For record_option: price, payee, terms, url, at"},
            "confirm": {"type": "object",
                        "description": "For record_confirm: request_id, amount, payee, user_yes, at"},
            "pay_page_total": {"type": "number",
                               "description": "For record_amounts: the total on the pay page"},
            "charged_amount": {"type": "number",
                               "description": "For record_amounts: the amount actually charged"},
            "order_ref": {"type": "string",
                          "description": "For record_amounts: the merchant confirmation reference"},
        }, "required": ["action"]},
        handler=booking_trail_handler,
    )
    registry.register(
        name="run_proof_chain",
        description="Run one of the four non-game proof chains end to end as a live_chain turn: 'fusion' (write the Fusion script, run it, measure the STL against the spoken spec, slice, verify the G-code), 'video_edit' (check the clips, build the real OTIO cut timeline, verify it, import into Resolve, export, verify the export — when no keep_ranges are supplied, the chain transcribes the video itself first and silence-cuts from that transcript), 'daw' (compose the note plan, write the project, render the backing track, verify the WAV, open it in LMMS), or 'migration' (inventory the old PC with hashes, copy folder by folder, re-hash every copy, write the ledger). Every step is verified before the next runs; a failed step halts honestly. This asks first.",
        parameters={"type": "object", "properties": {
            "chain": {"type": "string",
                      "description": "fusion, video_edit, daw or migration"},
            "inputs": {"type": "object",
                       "description": "The chain's inputs (work_dir, scripts/commands, specs — per chain)"},
            "work_dir": {"type": "string",
                         "description": "Working folder for the chain (used when inputs do not name one)"},
        }, "required": ["chain", "inputs"]},
        handler=run_proof_chain_handler,
    )
