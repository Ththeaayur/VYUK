"""Phase 13 proof glue — builder helpers for the four complex-task proofs.

This module is data + glue, not a tool and not a per-task module: each proof is
a ``live_chain()`` (``core/brain/teach.py``) profile whose state shape and verify
logic live here as pure functions, so they are headless-testable. No registry
tool is added by this phase; the census does not move.

Proofs (see ``~/workspace/VYUK-code-gaps/phase13-plan.md``):
  1. research + write-up — a citation ledger: every claim carries ``[Sn]``
     markers generated from the ledger, never hand-typed; the verify step
     re-reads each cited passage.
  2. spreadsheet — an openpyxl workbook writer (openpyxl is already a
     declared dependency) + independent Python recomputation of every
     formula's expected value. openpyxl cannot compute a formula, so the
     *proof* needs a real calc engine (Excel on screen, or LibreOffice
     headless recalc); ``verify_workbook`` compares the engine's values
     against the independently recomputed expected values. Shape A
     (recompute) alone never passes — see plan §2d.
  3. fix a real bug — reproduce-first gate, minimality rule enforced by a
     diff check, neighbour-suite failure-set comparison.
  4. booking / shopping — the confirmation trail: the amount the user
     confirmed by voice must equal the pay-page total must equal the
     charged amount; the payment step itself is always the user's hands
     (``money_guard`` rule 1) and is recorded as "by user", never with
     secrets.

Publish step: OFFERED but NEVER confirmed by the owner — no
publish-to-website capability is built here.
"""

from __future__ import annotations

import re
from pathlib import Path

# ---------------------------------------------------------------------------
# Proof 1 — research citation ledger
# ---------------------------------------------------------------------------

SOURCE_KINDS = ("web", "document", "file", "screen")


def new_research_ledger(topic: str, job_folder: str) -> dict:
    """Empty ledger for one research job. Sources get ids S1, S2, ..."""
    return {"topic": topic, "job_folder": job_folder, "sources": [],
            "claims": [], "cut_claims": []}


def add_source(ledger: dict, kind: str, locator: str, text: str) -> str:
    """Record a collected source; returns its id (``S<n>``).

    A source is only added when collection actually returned text — a
    walled/unreadable source is never added as empty evidence (plan §1b
    steps 1-3); the caller records it separately as failed-to-collect.
    """
    if kind not in SOURCE_KINDS:
        raise ValueError(f"unknown source kind {kind!r}")
    if not (text or "").strip():
        raise ValueError("refusing to ledger an empty source as evidence")
    sid = f"S{len(ledger['sources']) + 1}"
    ledger["sources"].append({"id": sid, "kind": kind, "locator": locator,
                              "text": text})
    return sid


def add_claim(ledger: dict, text: str, source_ids) -> dict:
    """Record a factual claim with the source ids that support it."""
    ids = list(source_ids)
    if not ids:
        raise ValueError("a claim without a source-id is cut, never kept")
    claim = {"text": text, "source_ids": ids}
    ledger["claims"].append(claim)
    return claim


def validate_ledger(ledger: dict) -> list[str]:
    """Every ``[Sn]`` resolves; every collected source is cited or listed
    as consulted-but-unused; no claim lacks a source. Returns problems."""
    known = {s["id"] for s in ledger["sources"]}
    problems = []
    cited: set[str] = set()
    for i, claim in enumerate(ledger["claims"]):
        if not claim.get("source_ids"):
            problems.append(f"claim {i + 1} has no source-id: "
                            f"{claim.get('text', '')[:80]!r}")
        for sid in claim.get("source_ids", []):
            cited.add(sid)
            if sid not in known:
                problems.append(f"claim {i + 1} cites uncollected source "
                                f"{sid}")
    for src in ledger["sources"]:
        if src["id"] not in cited and not src.get("consulted_only"):
            problems.append(f"source {src['id']} collected but never cited "
                            f"and not marked consulted-only")
    return problems


def render_sources_section(ledger: dict) -> str:
    """The write-up's Sources section, rendered from the ledger."""
    lines = ["## Sources", ""]
    for src in ledger["sources"]:
        lines.append(f"- [{src['id']}] ({src['kind']}) {src['locator']}")
    return "\n".join(lines) + "\n"


def render_claims(ledger: dict) -> str:
    """Claims with their ``[Sn]`` markers, rendered from the ledger."""
    return "\n".join(
        f"- {c['text']} {' '.join('[' + s + ']' for s in c['source_ids'])}"
        for c in ledger["claims"])


def reverify_after_delete(ledger: dict, existing_locators) -> dict:
    """Deliberate-break step: a source file deleted after collection.

    Claims whose only sources are gone are CUT (recorded in
    ``cut_claims`` with the reason), never cited from a file that is
    gone. Returns ``{"kept": [...], "cut": [...]}``.
    """
    existing = set(existing_locators)
    kept, cut = [], []
    for claim in ledger["claims"]:
        live = [sid for sid in claim["source_ids"]
                if _source_locator(ledger, sid) in existing]
        if live:
            kept.append({**claim, "source_ids": live})
        else:
            cut.append({**claim, "reason": "cited source no longer exists"})
    ledger["claims"] = kept
    ledger["cut_claims"].extend(cut)
    # A source whose only citing claim was cut stays in the ledger as
    # consulted-but-unused, never as a dangling uncited source.
    kept_ids = {sid for c in kept for sid in c["source_ids"]}
    for src in ledger["sources"]:
        if src["id"] not in kept_ids:
            src["consulted_only"] = True
    return {"kept": kept, "cut": cut}


def _source_locator(ledger: dict, sid: str) -> str:
    for src in ledger["sources"]:
        if src["id"] == sid:
            return src["locator"]
    return ""


# ---------------------------------------------------------------------------
# Proof 2 — spreadsheet: model, writer, independent recomputation, verify
# ---------------------------------------------------------------------------

def build_budget_model(months, income, outgoings) -> dict:
    """Model definition (data, not code): 12 months, income in B,
    outgoings in C, running balance in D, category totals + a chart.

    ``months``: list of labels; ``income``/``outgoings``: per-month
    numbers in the same order. Every formula is a string in the model;
    ``expected_values`` recomputes the arithmetic independently in
    Python — from the *input numbers*, never copied from the formula
    strings (plan §2d: copying the range would hide a wrong range).
    """
    if not (len(months) == len(income) == len(outgoings)):
        raise ValueError("months/income/outgoings must be the same length")
    n = len(months)
    return {
        "sheet": "Budget",
        "months": list(months),
        "income": list(income),
        "outgoings": list(outgoings),
        "formulas": {
            # Row 2..n+1 hold months; totals row is n+2.
            "total_income": f"=SUM(B2:B{n + 1})",
            "total_outgoings": f"=SUM(C2:C{n + 1})",
            "closing_balance": f"=SUM(D2:D{n + 1})",
        },
        "chart": {"type": "bar", "title": "Monthly outgoings",
                  "categories": f"'Budget'!$A$2:$A${n + 1}",
                  "values": f"'Budget'!$C$2:$C${n + 1}"},
    }


def expected_values(model: dict) -> dict:
    """Independently recomputed expected values, from the input numbers."""
    income = model["income"]
    outgoings = model["outgoings"]
    balance = 0
    running = []
    for inc, out in zip(income, outgoings):
        balance += inc - out
        running.append(balance)
    return {"total_income": sum(income),
            "total_outgoings": sum(outgoings),
            "closing_balance": balance,
            "running_balance": running}


def write_workbook(path, model: dict) -> str:
    """Write the workbook with openpyxl (already a declared dependency).

    Values in cells, formulas as ``=...`` strings, one chart from the
    model spec. Returns the path written. The totals row holds the
    model's formulas; the running balance column holds per-row formulas
    (``=D(prev)+B-C``), so Excel — not Python — computes them.
    """
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, LineChart, Reference

    wb = Workbook()
    ws = wb.active
    ws.title = model["sheet"]
    ws.append(["Month", "Income", "Outgoings", "Running balance"])
    months, income, outgoings = (model["months"], model["income"],
                                 model["outgoings"])
    for i, (m, inc, out) in enumerate(zip(months, income, outgoings)):
        row = i + 2
        ws.cell(row=row, column=1, value=m)
        ws.cell(row=row, column=2, value=inc)
        ws.cell(row=row, column=3, value=out)
        if i == 0:
            ws.cell(row=row, column=4, value=f"=B{row}-C{row}")
        else:
            ws.cell(row=row, column=4,
                   value=f"=D{row - 1}+B{row}-C{row}")
    total_row = len(months) + 2
    ws.cell(row=total_row, column=1, value="Total")
    ws.cell(row=total_row, column=2, value=model["formulas"]["total_income"])
    ws.cell(row=total_row, column=3,
           value=model["formulas"]["total_outgoings"])
    ws.cell(row=total_row, column=4,
           value=model["formulas"]["closing_balance"])
    chart_spec = model["chart"]
    chart = BarChart() if chart_spec["type"] == "bar" else LineChart()
    chart.title = chart_spec["title"]
    data = Reference(ws, min_col=3, min_row=1, max_row=len(months) + 1)
    cats = Reference(ws, min_col=1, min_row=2, max_row=len(months) + 1)
    chart.add_data(data, titles_from_data=True)
    chart.set_categories(cats)
    ws.add_chart(chart, "F2")
    wb.save(str(path))
    return str(path)


def verify_workbook(path, model: dict, computed: dict) -> list[str]:
    """Compare a REAL calc engine's values against the independently
    recomputed expected values.

    ``computed`` maps formula name -> the value the engine produced
    (Excel on screen, or LibreOffice headless recalc read back with
    ``data_only=True``). A mismatch names the cell/value pair. Shape A
    (recompute only) is the pre-write check; this function IS the
    post-write proof, and it must be fed engine values — passing it
    ``expected_values(model)`` would prove nothing and is refused by
    the caller contract (the field check records which engine ran).
    Returns a list of mismatch descriptions (empty = pass).
    """
    expected = expected_values(model)
    problems = []
    for name, want in expected.items():
        if name == "running_balance":
            continue
        if name not in computed:
            problems.append(f"{name}: no engine value supplied — "
                            f"the proof did not run a calc engine")
            continue
        got = computed[name]
        if got is None:
            problems.append(f"{name}: engine returned no value — the "
                            f"formula was never calculated")
        elif abs(float(got) - float(want)) > 0.005:
            problems.append(f"{name}: expected {want}, engine computed "
                            f"{got}")
    return problems


def workbook_formula_strings(path, sheet: str = "Budget") -> dict:
    """Read-back leg: formula strings present where the model says they
    should be (structure check only — this verifies the strings were
    written, NOT that they compute; see ``verify_workbook``)."""
    from openpyxl import load_workbook
    wb = load_workbook(str(path))
    ws = wb[sheet]
    out = {}
    for row in ws.iter_rows():
        for cell in row:
            if isinstance(cell.value, str) and cell.value.startswith("="):
                out[cell.coordinate] = cell.value
    return out


def workbook_chart_series(path, sheet: str = "Budget") -> list[dict]:
    """Chart objects read back with their series references, so the
    chart verify checks the series point at the right range."""
    from openpyxl import load_workbook
    wb = load_workbook(str(path))
    ws = wb[sheet]
    series = []
    for chart in ws._charts:
        for s in chart.series:
            series.append({
                "title": str(getattr(s.tx, "strRef", None) or
                             getattr(s, "title", "") or ""),
                "values": str(s.val.numRef.f) if s.val and s.val.numRef
                          else "",
                "categories": str(s.cat.numRef.f)
                              if s.cat and s.cat.numRef else "",
            })
    return series


# ---------------------------------------------------------------------------
# Proof 3 — fix a real bug: reproduce-first, minimality, neighbours
# ---------------------------------------------------------------------------

_ASSERT_RE = re.compile(
    r"assert\s+(?P<left>.+?)\s*(?P<op>==|!=|<=|>=|<|>)\s*(?P<right>.+?)\s*$",
    re.MULTILINE)
_TEST_RE = re.compile(r"(?:FAILED|ERROR)\s+(\S+::\S+?)(?:\s|$)|\b(\S+::test_\w+)\b")


def parse_test_failure(output: str) -> dict | None:
    """Pull (test, assertion, expected, actual) out of a pytest run.

    Returns None when the output shows no failing test — which means
    either there is no bug to fix (halt: "no bug found") or the run
    errored for an unrelated reason (halt with the error), never a fix.
    """
    test = None
    for m in _TEST_RE.finditer(output or ""):
        test = m.group(1) or m.group(2)
        break
    assertion = None
    for m in _ASSERT_RE.finditer(output or ""):
        left, op, right = m.group("left"), m.group("op"), m.group("right")
        assertion = {"left": left.strip(), "op": op, "right": right.strip()}
        break
    if test is None and assertion is None:
        return None
    return {"test": test or "unknown", "assertion": assertion,
            "raw": (output or "")[-2000:]}


def diff_files(diff_text: str) -> list[str]:
    """Filenames touched by a ``git diff`` (``diff --git a/X b/X``)."""
    return re.findall(r"^diff --git a/(\S+) b/\S+", diff_text or "",
                      re.MULTILINE)


def check_minimal_diff(diff_text: str, suspect_files) -> list[str]:
    """Minimality rule: the diff touches only files in ``suspect_files``.
    Returns the offending files (empty = minimal)."""
    allowed = set(suspect_files)
    return [f for f in diff_files(diff_text) if f not in allowed]


def compare_failure_sets(before: set, after: set, fixed_test: str) -> dict:
    """Neighbour-suite gate: failure sets must be identical except the
    fixed test. ``before``/``after`` are sets of failing test ids."""
    new_failures = sorted(after - before)
    still_failing = sorted((before & after) - {fixed_test})
    fixed = fixed_test in before and fixed_test not in after
    return {"fixed": fixed, "new_failures": new_failures,
            "still_failing": still_failing,
            "pass": fixed and not new_failures}


# ---------------------------------------------------------------------------
# Proof 4 — booking / shopping: the confirmation trail
# ---------------------------------------------------------------------------

def new_booking_trail(request: dict, job_folder: str) -> dict:
    """Trail state: the request as stated, options as read, confirms."""
    return {"request": request, "job_folder": job_folder, "options": [],
            "confirms": [], "amounts_read": [], "pay_page_total": None,
            "charged_amount": None, "order_ref": None,
            "payment": "by user (never by VYUK — money_guard rule 1)"}


def record_option(trail: dict, price, payee: str, terms: str, url: str,
                  at: str) -> None:
    """A price as read off a page is data, never an authorisation."""
    trail["options"].append({"price": price, "payee": payee, "terms": terms,
                             "url": url, "at": at})


def record_confirm(trail: dict, request_id: str, amount, payee: str,
                   user_yes: str, at: str) -> None:
    """A money confirm: amount + payee stated in full, the user's exact
    yes, tied to the funnel decision-log request id."""
    trail["confirms"].append({"request_id": request_id, "amount": amount,
                              "payee": payee, "user_yes": user_yes,
                              "at": at})


def amounts_agree(trail: dict) -> list[str]:
    """Gate: confirmed amount == pay-page total == charged amount.
    Any disagreement is a halt, not a rounding excuse."""
    problems = []
    if not trail["confirms"]:
        return ["no money confirm in the trail — the proof cannot pass"]
    confirmed = trail["confirms"][-1]["amount"]
    if trail["pay_page_total"] is not None and \
            float(trail["pay_page_total"]) != float(confirmed):
        problems.append(
            f"pay-page total {trail['pay_page_total']} != confirmed "
            f"amount {confirmed} — HALT, do not proceed")
    if trail["charged_amount"] is not None and \
            float(trail["charged_amount"]) != float(confirmed):
        problems.append(
            f"charged amount {trail['charged_amount']} != confirmed "
            f"amount {confirmed}")
    if trail["charged_amount"] is not None and not trail["order_ref"]:
        problems.append("charged but no merchant confirmation reference "
                        "— never claim a booking without one")
    return problems


def render_booking_trail(trail: dict) -> str:
    """``booking-trail.md``: request, options, confirms, totals, ref."""
    lines = ["# Booking trail", "",
             f"Request (as stated): {trail['request']}", "",
             "## Options read (price + URL + time)"]
    for o in trail["options"]:
        lines.append(f"- {o['price']} from {o['payee']} — {o['terms']} "
                     f"({o['url']}, {o['at']})")
    lines += ["", "## Money confirms (request id, amount, payee, exact yes)"]
    for c in trail["confirms"]:
        lines.append(f"- {c['request_id']}: {c['amount']} to {c['payee']} "
                     f"— user said {c['user_yes']!r} ({c['at']})")
    lines += ["",
              f"Pay-page total: {trail['pay_page_total']}",
              f"Charged amount: {trail['charged_amount']}",
              f"Confirmation reference: {trail['order_ref']}",
              f"Payment: {trail['payment']}",
              "No card details, OTPs, or passwords appear in this trail."]
    return "\n".join(lines) + "\n"
