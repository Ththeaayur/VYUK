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

import math
import os
import re
import tempfile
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
    if not (locator or "").strip():
        raise ValueError(
            "refusing to ledger a source with no locator - a "
            "citation nobody can follow is not attribution")
    for existing in ledger["sources"]:
        if (existing["kind"] == kind
                and existing["locator"].strip().rstrip("/").lower()
                == locator.strip().rstrip("/").lower()):
            return existing["id"]
    sid = f"S{len(ledger['sources']) + 1}"
    ledger["sources"].append({"id": sid, "kind": kind, "locator": locator,
                              "text": text})
    return sid


def add_claim(ledger: dict, text: str, source_ids) -> dict:
    """Record a factual claim with the source ids that support it."""
    ids = list(source_ids)
    if not ids:
        raise ValueError("a claim without a source-id is cut, never kept")
    if not (text or "").strip():
        raise ValueError("refusing to ledger an empty claim")
    for existing in ledger["claims"]:
        if (existing["text"].strip().lower()
                == text.strip().lower()
                and list(existing["source_ids"]) == ids):
            return existing
    claim = {"text": text, "source_ids": ids}
    ledger["claims"].append(claim)
    return claim


def _ledger_numbers(text) -> set:
    found = set()
    for raw in re.findall(r"\d[\d,]*(?:\.\d+)?", str(text or "")):
        cleaned = raw.replace(",", "").rstrip(".")
        try:
            value = float(cleaned)
        except ValueError:
            continue
        found.add(str(int(value)) if value == int(value)
                  else str(value))
    return found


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
        cited_text = " ".join(
            src.get("text", "") for src in ledger["sources"]
            if src["id"] in claim.get("source_ids", []))
        unsupported = (_ledger_numbers(claim.get("text", ""))
                       - _ledger_numbers(cited_text))
        if unsupported and cited_text:
            problems.append(
                f"claim {i + 1} gives number(s) "
                + ", ".join(sorted(unsupported))
                + " that appear in none of its cited sources: "
                + f"{claim.get('text', '')[:80]!r}")
    for i, first in enumerate(ledger["claims"]):
        for second in ledger["claims"][i + 1:]:
            first_numbers = _ledger_numbers(first.get("text", ""))
            second_numbers = _ledger_numbers(second.get("text", ""))
            if not first_numbers or not second_numbers:
                continue
            if first_numbers & second_numbers:
                continue
            first_words = set(re.findall(
                r"[a-z]{4,}", str(first.get("text", "")).lower()))
            second_words = set(re.findall(
                r"[a-z]{4,}", str(second.get("text", "")).lower()))
            if len(first_words & second_words) >= 3:
                problems.append(
                    "conflicting claims give different numbers "
                    f"({', '.join(sorted(first_numbers))} vs "
                    f"{', '.join(sorted(second_numbers))}) for "
                    "what reads as the same fact - name the "
                    "disagreement in the write-up instead of "
                    "presenting both as settled: "
                    f"{first.get('text', '')[:60]!r} / "
                    f"{second.get('text', '')[:60]!r}")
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
    if not months:
        raise ValueError("at least one month is needed")
    if len(months) > 100000:
        raise ValueError("at most 100000 months per spreadsheet")
    for label in months:
        if not isinstance(label, str) or not label.strip():
            raise ValueError("every month label must be non-empty text")
        if len(label) > 32767:
            raise ValueError("a month label is longer than a "
                             "spreadsheet cell can hold (32767 chars)")
        if any(ord(ch) < 32 and ch not in "\t\n\r" or ord(ch) == 127
               for ch in label):
            raise ValueError("a month label contains control "
                             "characters a spreadsheet cannot store")
    for value in list(income) + list(outgoings):
        if isinstance(value, bool) \
                or not isinstance(value, (int, float)):
            raise ValueError("income and outgoings must be finite numbers")
        try:
            finite = math.isfinite(float(value))
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError("income and outgoings must be finite numbers")
    for total in (sum(float(v) for v in income),
                  sum(float(v) for v in outgoings)):
        if not math.isfinite(total):
            raise ValueError("the income and outgoings totals are "
                             "too large for a spreadsheet")
    n = len(months)
    return {
        "sheet": "Budget",
        "months": list(months),
        "income": list(income),
        "outgoings": list(outgoings),
        "formulas": {
            # Row 2..n+1 hold months; totals row is n+2. The closing
            # balance is the LAST running balance (row n+1), NOT the
            # sum of the running-balance column: summing the column
            # double-counts every month (a real engine exposes this
            # — LibreOffice recalc on the old "=SUM(D2:D13)" gave
            # 160 where the independent recomputation says 100).
            "total_income": f"=SUM(B2:B{n + 1})",
            "total_outgoings": f"=SUM(C2:C{n + 1})",
            "closing_balance": f"=D{n + 1}",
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
        label_cell = ws.cell(row=row, column=1, value=m)
        label_cell.data_type = "s"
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
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent),
                                    prefix=".vyuk-sheet-", suffix=".tmp")
    os.close(fd)
    try:
        wb.save(tmp_name)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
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
        elif isinstance(got, bool) \
                or not isinstance(got, (int, float)) \
                or not math.isfinite(float(got)):
            problems.append(f"{name}: engine returned {got!r}, which "
                            "is not a finite number")
        elif abs(float(got) - float(want)) > max(
                0.005, abs(float(want)) * 1e-9):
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
                "categories": str(
                    (s.cat.numRef.f if s.cat and s.cat.numRef else "")
                    or (s.cat.strRef.f if s.cat and s.cat.strRef
                        else "")),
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

    def cents(value):
        if isinstance(value, bool) \
                or not isinstance(value, (int, float)) \
                or not math.isfinite(float(value)):
            return None
        return int(round(float(value) * 100))

    confirmed = trail["confirms"][-1]["amount"]
    confirmed_cents = cents(confirmed)
    if confirmed_cents is None:
        problems.append(f"confirmed amount {confirmed!r} is not a "
                        "finite amount of money")
    for label, value in (("pay-page total", trail["pay_page_total"]),
                         ("charged amount", trail["charged_amount"])):
        if value is None:
            continue
        value_cents = cents(value)
        if value_cents is None:
            problems.append(f"{label} {value!r} is not a finite "
                            "amount of money")
        elif confirmed_cents is not None \
                and value_cents != confirmed_cents:
            problems.append(
                f"{label} {value} != confirmed amount {confirmed} "
                "— HALT, do not proceed")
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

# ---------------------------------------------------------------------------
# Wave 3a (wiring fix pass) — PRODUCTION CALLERS.
#
# Everything above this line was library-only: zero importers in
# core//gui/ on main, so the four Phase 13 proofs and the four 10f
# non-game chains had no voice path. This section is the one glue
# layer that closes W-09, W-10, W-11, W-12 and W-35 together:
#
#   * ``libreoffice_engine_values`` — the real calc-engine leg of
#     the spreadsheet proof (W-10): LibreOffice headless recalc,
#     read back data_only. On a Windows PC without LibreOffice the
#     caller reports honestly that no engine ran; it never claims
#     a Shape-A recompute is an engine verification.
#   * ``reproduce_test`` / ``verify_test_fix`` — the bug-fix gates
#     (W-11) as production calls: reproduce-first, minimal diff,
#     neighbour-suite comparison. pytest is preferred; when it is
#     not installed (this Linux lab) the runner falls back to the
#     stdlib unittest runner and ``parse_unittest_failure`` parses
#     its output into the same shape — a missing runner halts
#     honestly instead of faking a pass.
#   * ``build_research_writeup`` + ``CHAIN_PROFILES`` + the reads
#     table + ``run_proof_chain`` — the live_chain profiles
#     (W-09 research, W-11 bugfix, W-35 fusion / video / DAW /
#     migration) and the one production caller that runs them
#     through ``live_chain``. Every effectful step is a REAL
#     registered funnel tool (write_file, run_command, sync_folder,
#     video_cut_timeline, generate_beat, fix_failing_test); every
#     verify step is a read that re-reads the artifact from disk.
#     App-driving commands (the Fusion invocation, the Resolve
#     import/export, the LMMS open) are INPUTS the brain supplies
#     — the chain sequences and verifies them, it does not invent
#     them. The video chain starts from keep_ranges the brain
#     derived from a transcript; the transcribe step itself is
#     W-80's (Wave 3d), not this layer's.
#
# The chain executor (``_chain_executor``) routes every step
# through the funnel (``funnel_tool_executor``) EXCEPT
# ``fix_failing_test`` inside the bugfix profile, which is called
# directly: the outer chain call is already confirm-gated at the
# funnel boundary, and the reproduce/verify steps must return
# structured data (failure sets) the profile branches on — the
# funnel stringifies handler returns, which would lose them.
# This is the same shape as Phase 22's review turn, whose
# executor is local step functions, not the funnel.
# ---------------------------------------------------------------------------

import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import wave

from .teach import live_chain, profile_builder

__all__ = [
    "bundled_python_path",
    "libreoffice_engine_values",
    "parse_unittest_failure",
    "reproduce_test",
    "verify_test_fix",
    "build_research_writeup",
    "CHAIN_PROFILES",
    "proof_chain_reads",
    "run_proof_chain",
]


# ---------------------------------------------------------------------------
# W-10 — spreadsheet: real calc-engine values
# ---------------------------------------------------------------------------

def libreoffice_engine_values(path, model: dict, *, timeout: int = 180) -> dict:
    """Recalculate ``path`` with a real calc engine and read the
    totals back.

    Runs LibreOffice headless (``soffice --convert-to xlsx``) into
    a scratch dir and reads the totals row with ``data_only=True``,
    so the values are the engine's, not openpyxl's formula strings.
    Returns ``{"ok": True, "computed": {...}}`` or ``{"ok": False,
    "reason": ...}`` when no engine is installed or the recalc
    fails — the caller must report that honestly and never claim
    the proof passed on a recompute alone.
    """
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return {"ok": False,
                "reason": "no calc engine on this machine — "
                          "LibreOffice is not installed, so the "
                          "formulas were written but never "
                          "calculated by an engine"}
    import tempfile
    from openpyxl import load_workbook

    n = len(model["months"])
    total_row = n + 2
    try:
        with tempfile.TemporaryDirectory(prefix="vyuk-recalc-") as tmp:
            proc = subprocess.run(
                [soffice, "--headless", "--convert-to", "xlsx",
                 "--outdir", tmp, str(path)],
                capture_output=True, text=True, timeout=timeout)
            if proc.returncode != 0:
                return {"ok": False,
                        "reason": "the calc engine failed to "
                                  f"recalculate: {(proc.stderr or '')[-300:]}"}
            recalculated = Path(tmp) / Path(str(path)).name
            if not recalculated.exists():
                return {"ok": False,
                        "reason": "the calc engine produced no file"}
            wb = load_workbook(str(recalculated), data_only=True)
            ws = wb[model["sheet"]]
            computed = {
                "total_income": ws.cell(row=total_row, column=2).value,
                "total_outgoings": ws.cell(row=total_row, column=3).value,
                "closing_balance": ws.cell(row=total_row, column=4).value,
            }
    except subprocess.TimeoutExpired:
        return {"ok": False,
                "reason": "the calc engine timed out recalculating "
                          "the workbook"}
    except Exception as exc:  # noqa: BLE001 — an engine failure is data
        return {"ok": False,
                "reason": f"the calc engine run failed: {exc}"}
    missing = [k for k, v in computed.items() if v is None]
    if missing:
        return {"ok": False,
                "reason": "the engine returned no value for "
                          + ", ".join(missing) + " — the formulas "
                          "were never calculated"}
    return {"ok": True, "computed": computed}


# ---------------------------------------------------------------------------
# W-11 — bug-fix gates as production calls
# ---------------------------------------------------------------------------

def _run_capture(cmd, cwd, timeout: int = 120) -> tuple[int, str]:
    """Run ``cmd`` in ``cwd``; return (returncode, combined output)."""
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NO_WINDOW", 0)
    if cmd and str(cmd[0]) != sys.executable:
        kwargs["env"] = {
            key: value for key, value in os.environ.items()
            if key not in ("PYTHONHOME", "PYTHONPATH")}
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True,
                              text=True, timeout=timeout, **kwargs)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        return -1, "the test run timed out"
    except FileNotFoundError as exc:
        return -1, f"could not run the test command: {exc}"
    except OSError as exc:
        return -1, f"could not run the test command: {exc}"


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False)
                or hasattr(sys, "_MEIPASS"))


def bundled_python_path() -> Path | None:
    exe_dir = Path(sys.executable).resolve().parent
    candidates = (
        exe_dir / "_internal" / "python" / "python.exe",
        exe_dir / "python" / "python.exe",
        exe_dir / "_internal" / "python" / "python",
        exe_dir / "python" / "python",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


_FROZEN_NO_PYTHON_REASON = (
    "I cannot run tests from the installed app yet: this build "
    "has no bundled Python interpreter, and the app program "
    "itself cannot run test code. The fix-a-bug proof needs a "
    "build that ships the bundled Python, or a source checkout "
    "where a real Python is available.")


def _test_interpreter() -> str | None:
    if not _is_frozen():
        return sys.executable
    bundled = bundled_python_path()
    return str(bundled) if bundled is not None else None


def _pytest_available(interpreter: str | None = None) -> bool:
    if interpreter is not None and interpreter != sys.executable:
        return False
    import importlib.util
    return importlib.util.find_spec("pytest") is not None


_UNITTEST_FAIL_RE = re.compile(
    r"^(?:FAIL|ERROR): (\S+) \((\S+)\)", re.MULTILINE)
_UNITTEST_ASSERT_RE = re.compile(
    r"AssertionError: (.+)$", re.MULTILINE)


def parse_unittest_failure(output: str) -> dict | None:
    """Pull (test, assertion) out of a ``python -m unittest`` run,
    in the same shape as ``parse_test_failure`` returns for pytest.

    Returns None when the output shows no failing test — which
    means either there is no bug to fix (halt: "no bug found")
    or the run errored for an unrelated reason (halt with the
    error), never a fix.
    """
    output = output or ""
    match = _UNITTEST_FAIL_RE.search(output)
    if match is None:
        return None
    # group(2) is already the full dotted id
    # ("test_calc.TestCalc.test_add"); group(1) is just the bare
    # test name — joining them would double the test name.
    test_id = match.group(2)
    assertion = None
    assert_match = _UNITTEST_ASSERT_RE.search(output)
    if assert_match:
        text = assert_match.group(1).strip()
        op_match = re.search(r"(.+?)\s*(==|!=|<=|>=|<|>)\s*(.+)",
                             text)
        if op_match:
            assertion = {"left": op_match.group(1).strip(),
                         "op": op_match.group(2),
                         "right": op_match.group(3).strip()}
        else:
            assertion = {"left": text, "op": "!=",
                         "right": "expected value"}
    return {"test": test_id, "assertion": assertion,
            "raw": output[-2000:]}


def _derive_test_file(test: str, repo_path) -> str | None:
    """The test file for a test id (pytest ``a.py::C::t`` or
    unittest dotted ``a.C.t``); None when it cannot be derived."""
    head = (test or "").split("::")[0]
    if head.endswith(".py"):
        candidate = Path(repo_path) / head
        return str(candidate) if candidate.exists() else None
    module = head.split(".")[0]
    candidate = Path(repo_path) / f"{module}.py"
    return str(candidate) if candidate.exists() else None


def _neighbour_failures(runner: str, test_file, repo_path,
                        interpreter: str | None = None) -> set:
    """Failure-set of the whole test file (the neighbour suite)."""
    if not test_file:
        return set()
    interpreter = interpreter or _test_interpreter()
    if interpreter is None:
        return set()
    if runner == "pytest":
        _rc, output = _run_capture(
            [interpreter, "-m", "pytest", str(test_file), "-q"],
            repo_path)
        return set(re.findall(r"FAILED (\S+::\S+)", output or ""))
    module = Path(str(test_file)).stem
    _rc, output = _run_capture(
        [interpreter, "-m", "unittest", module], repo_path)
    failures = set()
    for match in _UNITTEST_FAIL_RE.finditer(output or ""):
        # group(2) is already the full dotted id.
        failures.add(match.group(2))
    return failures


def reproduce_test(test: str, repo_path, test_file=None) -> dict:
    """Reproduce-first gate, in production.

    Runs the named test (pytest when installed, else the stdlib
    unittest runner), parses the failure, and captures the
    neighbour suite's failure set BEFORE any fix. Returns
    ``{"ok": True, "test", "failure", "before_failures",
    "runner"}`` — or ``{"ok": False, "reason": ...}`` when the
    test passes (no bug to fix: halt, never a fix) or the test
    cannot be run at all.
    """
    repo = Path(str(repo_path or "."))
    if not repo.is_dir():
        return {"ok": False,
                "reason": f"no repo at {repo_path}"}
    if not (test or "").strip():
        return {"ok": False, "reason": "no test was named to reproduce"}
    interpreter = _test_interpreter()
    if interpreter is None:
        return {"ok": False, "reason": _FROZEN_NO_PYTHON_REASON}
    test_file = test_file or _derive_test_file(test, repo)
    if _pytest_available(interpreter):
        runner = "pytest"
        _rc, output = _run_capture(
            [interpreter, "-m", "pytest", str(test), "-q"], repo)
        failure = parse_test_failure(output)
        test_id = (failure or {}).get("test") or test
    else:
        runner = "unittest"
        dotted = (test or "").replace(".py", "").replace("::", ".")
        _rc, output = _run_capture(
            [interpreter, "-m", "unittest", dotted], repo)
        failure = parse_unittest_failure(output)
        test_id = (failure or {}).get("test") or dotted
    if failure is None:
        return {"ok": False,
                "reason": "the test did not fail when reproduced — "
                          "there is no bug to fix here (or the run "
                          "errored before the test ran)",
                "runner": runner, "output_tail": (output or "")[-1000:]}
    before = _neighbour_failures(runner, test_file, repo, interpreter)
    return {"ok": True, "test": test_id, "failure": failure,
            "before_failures": sorted(before), "runner": runner,
            "output_tail": (output or "")[-1000:]}


def _as_list(value, name: str) -> list:
    """A list arg that may arrive as a list, a JSON string, or a
    Python-literal string (profile substitution stringifies
    structured state). Anything else is refused, never guessed."""
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            try:
                parsed = ast.literal_eval(text)
            except (ValueError, SyntaxError):
                raise ValueError(
                    f"{name} is not a list I can read: {text[:120]!r}")
        if not isinstance(parsed, list):
            raise ValueError(f"{name} is not a list: {text[:120]!r}")
        return list(parsed)
    raise ValueError(f"{name} is not a list: {value!r}")


def verify_test_fix(test: str, repo_path, test_file=None,
                    suspect_files=None, before_failures=None) -> dict:
    """Minimality + neighbour gates, in production.

    Diffs the repo (git), refuses a diff that touches files
    outside ``suspect_files``, re-runs the test and the neighbour
    suite, and compares failure sets. Returns ``{"ok": True/False,
    "fixed", "offending_files", "comparison", ...}`` — ``ok`` is
    True only when the test is fixed, no new failure appeared,
    and the diff stayed minimal.
    """
    repo = Path(str(repo_path or "."))
    if not repo.is_dir():
        return {"ok": False,
                "reason": f"no repo at {repo_path}"}
    if shutil.which("git") is None:
        return {"ok": False,
                "reason": "git is not installed, so the diff "
                          "minimality gate cannot run"}
    try:
        suspects = _as_list(suspect_files, "suspect_files")
        before = set(_as_list(before_failures, "before_failures"))
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    interpreter = _test_interpreter()
    if interpreter is None:
        return {"ok": False, "reason": _FROZEN_NO_PYTHON_REASON}
    test_file = test_file or _derive_test_file(test, repo)
    _rc, diff_text = _run_capture(["git", "-C", str(repo), "diff"],
                                  repo)
    _rc2, status_text = _run_capture(
        ["git", "-C", str(repo), "status", "--porcelain",
         "--untracked-files=all"], repo)
    changed = set(diff_files(diff_text))
    for line in (status_text or "").splitlines():
        entry = line[3:].strip() if len(line) > 3 else ""
        if " -> " in entry:
            entry = entry.split(" -> ", 1)[1]
        entry = entry.strip('"')
        if entry and "__pycache__/" not in entry \
                and not entry.endswith((".pyc", ".pyo")) \
                and not entry.startswith(".pytest_cache/"):
            changed.add(entry.replace("\\", "/"))
    allowed = {str(item).replace("\\", "/").lstrip("./")
               for item in suspects}
    offending = sorted(name for name in changed
                       if name.replace("\\", "/") not in allowed)
    if _pytest_available(interpreter):
        runner = "pytest"
        _rc, output = _run_capture(
            [interpreter, "-m", "pytest", str(test), "-q"], repo)
        failure = parse_test_failure(output)
        test_id = (failure or {}).get("test") or test
        fixed_now = failure is None
    else:
        runner = "unittest"
        dotted = (test or "").replace(".py", "").replace("::", ".")
        _rc, output = _run_capture(
            [interpreter, "-m", "unittest", dotted], repo)
        failure = parse_unittest_failure(output)
        test_id = (failure or {}).get("test") or dotted
        fixed_now = failure is None
    after = _neighbour_failures(runner, test_file, repo, interpreter)
    comparison = compare_failure_sets(before, after, test_id)
    # compare_failure_sets derives "fixed" from set membership;
    # the re-run above is the same fact — keep them consistent.
    comparison["fixed"] = fixed_now and test_id in before
    comparison["pass"] = (comparison["fixed"]
                          and not comparison["new_failures"])
    ok = comparison["pass"] and not offending
    return {"ok": ok, "fixed": comparison["fixed"],
            "new_failures": comparison["new_failures"],
            "still_failing": comparison["still_failing"],
            "offending_files": offending,
            "diff_files": sorted(changed),
            "after_failures": sorted(after),
            "runner": runner,
            "reason": "" if ok else (
                "the diff touched files outside the suspect list: "
                + ", ".join(offending) if offending else
                "the fix did not hold: "
                + ("the test still fails" if not comparison["fixed"]
                   else "new failures appeared: "
                        + ", ".join(comparison["new_failures"])))}


# ---------------------------------------------------------------------------
# W-09 — research: ledger -> validate -> write -> re-read
# ---------------------------------------------------------------------------

def _as_json_list(value, name: str) -> list:
    """Sources/claims arrive as a list or a JSON string."""
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError as exc:
            raise ValueError(f"{name} is not JSON I can read: {exc}")
        if not isinstance(parsed, list):
            raise ValueError(f"{name} is not a list")
        return list(parsed)
    raise ValueError(f"{name} is not a list")


def build_research_writeup(topic: str, sources, claims,
                           job_folder: str = "") -> dict:
    """Build the ledger and render the write-up from it.

    Every ``[Sn]`` marker in the rendered document is generated
    by ``render_claims`` from the ledger — never hand-typed.
    Returns ``{"ok": True, "doc", "source_ids", "claim_count"}``
    or ``{"ok": False, "reason": ...}`` when a source is empty,
    a claim has no source, or a cited source was never collected
    (the ledger refuses those instead of writing a document
    whose citations do not trace).
    """
    try:
        source_list = _as_json_list(sources, "sources")
        claim_list = _as_json_list(claims, "claims")
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    if not source_list:
        return {"ok": False,
                "reason": "no sources were collected, so there is "
                          "nothing to write up — collect first"}
    if not claim_list:
        return {"ok": False,
                "reason": "no claims were drawn from the sources, "
                          "so there is nothing to write up"}
    ledger = new_research_ledger(topic or "research",
                                 job_folder or "research")
    try:
        for src in source_list:
            add_source(ledger, src.get("kind", "web"),
                       src.get("locator", ""),
                       src.get("text", ""))
        for claim in claim_list:
            add_claim(ledger, claim.get("text", ""),
                      claim.get("source_ids") or [])
    except (ValueError, AttributeError) as exc:
        return {"ok": False, "reason": str(exc)}
    problems = validate_ledger(ledger)
    if problems:
        return {"ok": False,
                "reason": "the ledger does not validate: "
                          + "; ".join(problems),
                "problems": problems}
    doc = ("# " + (topic or "Research") + "\n\n"
           + render_claims(ledger) + "\n\n"
           + render_sources_section(ledger))
    return {"ok": True, "doc": doc, "ledger": ledger,
            "source_ids": [s["id"] for s in ledger["sources"]],
            "claim_count": len(ledger["claims"])}


# ---------------------------------------------------------------------------
# W-09 / W-11 / W-35 — the live_chain profiles (data) + reads + runner
# ---------------------------------------------------------------------------

#: The production profiles. Each phase names one REAL registered
#: funnel tool (or a read that re-reads an artifact from disk);
#: nothing here names a SIM, a stand-in, or a test-only helper.
#: App-driving commands (Fusion, Resolve, LMMS) are inputs — the
#: chain sequences and verifies them, it does not invent them.
CHAIN_PROFILES = {
    "research": {
        "id": "research",
        "phases": [
            {"name": "build_ledger",
             "step": {"read": "build_ledger", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "ledger",
                      "detail": "build the citation ledger from the "
                                "collected sources"},
             "next": "validate_ledger"},
            {"name": "validate_ledger",
             "step": {"read": "validate_ledger_read", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "validation",
                      "detail": "every [Sn] resolves; every source "
                                "cited or consulted-only"},
             "next": "write_doc"},
            {"name": "write_doc",
             "step": {"tool": "write_file",
                      "args": {"filepath": "{output_path}",
                               "content": "{ledger.doc}"},
                      "verify": {"kind": "ok"},
                      "store_as": "write_doc",
                      "detail": "write the sourced write-up"},
             "next": "verify_doc"},
            {"name": "verify_doc",
             "step": {"read": "verify_writeup", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "verification",
                      "detail": "re-read the write-up: every [Sn] "
                                "traces to a ledger source"},
             "next": "report"},
            {"name": "report", "step": None},
        ],
    },
    "bugfix": {
        "id": "bugfix",
        "phases": [
            {"name": "reproduce",
             "step": {"tool": "fix_failing_test",
                      "args": {"action": "reproduce",
                               "test": "{test}",
                               "repo_path": "{repo_path}",
                               "test_file": "{test_file}"},
                      "verify": {"kind": "ok"},
                      "store_as": "reproduce",
                      "detail": "reproduce the failure first"},
             "next": "fix"},
            {"name": "fix",
             "step": {"tool": "write_file",
                      "args": {"filepath": "{fixed_path}",
                               "content": "{fixed_content}"},
                      "verify": {"kind": "ok"},
                      "store_as": "fix",
                      "detail": "apply the fix"},
             "next": "verify_fix"},
            {"name": "verify_fix",
             "step": {"tool": "fix_failing_test",
                      "args": {"action": "verify_fix",
                               "test": "{test}",
                               "repo_path": "{repo_path}",
                               "test_file": "{test_file}",
                               "suspect_files": "{suspect_files}",
                               "before_failures":
                                   "{reproduce.before_failures}"},
                      "verify": {"kind": "ok"},
                      "store_as": "verification",
                      "detail": "minimal diff, test fixed, neighbours "
                                "compared"},
             "next": "report"},
            {"name": "report", "step": None},
        ],
    },
    "fusion": {
        "id": "fusion",
        "phases": [
            {"name": "write_script",
             "step": {"tool": "write_file",
                      "args": {"filepath": "{work_dir}/{script_name}",
                               "content": "{script}"},
                      "verify": {"kind": "ok"},
                      "store_as": "write_script",
                      "detail": "write the Fusion script"},
             "next": "run_fusion"},
            {"name": "run_fusion",
             "step": {"tool": "run_command",
                      "args": {"command": "{fusion_command}",
                               "confirm": True,
                               "working_directory": "{work_dir}"},
                      "verify": {"kind": "ok"},
                      "store_as": "fusion_run",
                      "detail": "run the script in Fusion",
                      "stage": "app_ms"},
             "next": "judge_run"},
            {"name": "judge_run",
             "step": {"read": "read_log_exit",
                      "args": {"log_path": "{work_dir}/fusion.log"},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "fusion_judge",
                      "detail": "read the Fusion run's exit code"},
             "next": {"field": "fusion_judge.exit", "equals": 0,
                      "then": "verify_stl", "else": "read_script",
                      "max_attempts": 3, "attempt_key": "fix_attempts",
                      "give_up": "ask_user"}},
            {"name": "read_script",
             "step": {"read": "read_text_file",
                      "args": {"path": "{work_dir}/{script_name}"},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "script_file",
                      "detail": "read the script back before fixing it"},
             "next": "fix_script"},
            {"name": "fix_script",
             "step": {"tool": "write_file",
                      "args": {"filepath": "{work_dir}/{script_name}",
                               "content": "{fixed_script}"},
                      "verify": {"kind": "ok"},
                      "store_as": "fix_script",
                      "detail": "fix the script from the spec "
                                "(attempt)"},
             "next": "run_fusion"},
            {"name": "verify_stl",
             "step": {"read": "verify_stl",
                      "args": {"path": "{work_dir}/{stl_name}",
                               "spec_height_mm": "{spec_height_mm}"},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "stl",
                      "detail": "measure the STL bounds against the "
                                "spoken spec"},
             "next": {"field": "stl.height_matches",
                      "equals": True,
                      "then": "slice", "else": "read_script",
                      "max_attempts": 3, "attempt_key": "fix_attempts",
                      "give_up": "ask_user"}},
            {"name": "ask_user",
             "halt": "I tried 3 fixes and the part is still the wrong "
                     "size, so I stopped and am asking you instead of "
                     "looping forever."},
            {"name": "slice",
             "step": {"tool": "run_command",
                      "args": {"command": "{slice_command}",
                               "confirm": True,
                               "working_directory": "{work_dir}"},
                      "verify": {"kind": "ok"},
                      "store_as": "slice_run",
                      "detail": "slice the STL",
                      "stage": "app_ms"},
             "next": "judge_slice"},
            {"name": "judge_slice",
             "step": {"read": "read_log_exit",
                      "args": {"log_path": "{work_dir}/slice.log"},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "slice_judge",
                      "detail": "read the slicer's exit code"},
             "next": {"field": "slice_judge.exit", "equals": 0,
                      "then": "verify_gcode", "else": "halt_slice"}},
            {"name": "halt_slice",
             "halt": "the slicer failed — the log names the reason, "
                     "and I stopped rather than hand over G-code "
                     "that was never made."},
            {"name": "verify_gcode",
             "step": {"read": "verify_gcode",
                      "args": {"path": "{work_dir}/{gcode_name}"},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "gcode",
                      "detail": "verify the G-code (layers present)"},
             "next": "report"},
            {"name": "report", "step": None},
        ],
    },
    "video_edit": {
        # W-80 (Wave 3d): the transcribe-first leg is IN the
        # chain now. check_clips branches on "transcribe_first"
        # (defaulted in run_proof_chain: True when no
        # keep_ranges were supplied and a video_path was): the
        # transcribe leg makes the transcript itself
        # (transcribe_video), reads its segments out of the
        # tool result (transcript_segments), and silence-cuts
        # from them — then joins the shared verify/import/export
        # leg with timeline_name "silence-cut". The keep_ranges
        # leg keeps its 3a shape untouched. App commands must
        # log their exit as VYUK_EXIT:<code> into
        # resolve_import.log / resolve_export.log — the judges read
        # the logs because run_command's funnel result does not
        # carry the exit code.
        "id": "video_edit",
        "phases": [
            {"name": "check_clips",
             "step": {"read": "check_files", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "clips",
                      "detail": "the clips exist before any cut"},
             "next": {"field": "transcribe_first", "equals": True,
                      "then": "transcribe", "else": "build_timeline"}},
            {"name": "transcribe",
             "step": {"tool": "transcribe_video",
                      "args": {"video_path": "{video_path}"},
                      "verify": {"kind": "ok"},
                      "store_as": "transcript",
                      "detail": "transcribe the video's audio "
                                "(Whisper, local)"},
             "next": "read_segments"},
            {"name": "read_segments",
             "step": {"read": "transcript_segments", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "segments",
                      "detail": "read the transcript's segments out "
                                "of the tool result"},
             "next": "silence_cut"},
            {"name": "silence_cut",
             "step": {"tool": "video_silence_cut",
                      "args": {"segments": "{segments.segments_json}",
                               "clip_path": "{video_path}",
                               "job_dir": "{job_dir}"},
                      "verify": {"kind": "ok"},
                      "store_as": "cut",
                      "detail": "cut the pauses from the transcript's "
                                "segments (real OTIO)"},
             "next": "verify_otio"},
            {"name": "build_timeline",
             "step": {"tool": "video_cut_timeline",
                      "args": {"name": "{timeline_name}",
                               "keep_ranges": "{keep_ranges}",
                               "job_dir": "{job_dir}"},
                      "verify": {"kind": "ok"},
                      "store_as": "timeline",
                      "detail": "build the cut timeline (real OTIO)"},
             "next": "verify_otio"},
            {"name": "verify_otio",
             "step": {"read": "verify_otio", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "otio",
                      "detail": "re-read the OTIO: clip count and "
                                "total duration"},
             "next": "import_resolve"},
            {"name": "import_resolve",
             "step": {"tool": "run_command",
                      "args": {"command": "{resolve_import_command}",
                               "confirm": True,
                               "working_directory": "{work_dir}"},
                      "verify": {"kind": "ok"},
                      "store_as": "import_run",
                      "detail": "import the timeline into Resolve",
                      "stage": "app_ms"},
             "next": "judge_import"},
            {"name": "judge_import",
             "step": {"read": "read_log_exit",
                      "args": {"log_path": "{work_dir}/resolve_import.log"},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "import_judge",
                      "detail": "read the Resolve import's exit code"},
             "next": {"field": "import_judge.exit", "equals": 0,
                      "then": "export_resolve", "else": "halt_import"}},
            {"name": "halt_import",
             "halt": "the Resolve import failed — the log names the "
                     "reason, and I stopped rather than export a "
                     "timeline that was never imported."},
            {"name": "export_resolve",
             "step": {"tool": "run_command",
                      "args": {"command": "{resolve_export_command}",
                               "confirm": True,
                               "working_directory": "{work_dir}"},
                      "verify": {"kind": "ok"},
                      "store_as": "export_run",
                      "detail": "export the cut from Resolve",
                      "stage": "app_ms"},
             "next": "judge_export"},
            {"name": "judge_export",
             "step": {"read": "read_log_exit",
                      "args": {"log_path": "{work_dir}/resolve_export.log"},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "export_judge",
                      "detail": "read the Resolve export's exit code"},
             "next": {"field": "export_judge.exit", "equals": 0,
                      "then": "verify_export", "else": "halt_export"}},
            {"name": "halt_export",
             "halt": "the Resolve export failed — the log names the "
                     "reason, and I stopped rather than claim a "
                     "video that was never rendered."},
            {"name": "verify_export",
             "step": {"read": "verify_export", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "export",
                      "detail": "the export exists and its duration "
                                "matches the target"},
             "next": "report"},
            {"name": "report", "step": None},
        ],
    },
    "daw": {
        "id": "daw",
        "phases": [
            {"name": "compose",
             "step": {"read": "compose_plan", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "plan",
                      "detail": "compose the note plan and check "
                                "every pitch is in range"},
             "next": "write_plan"},
            {"name": "write_plan",
             "step": {"tool": "write_file",
                      "args": {"filepath": "{work_dir}/note_plan.json",
                               "content": "{plan.plan_json}"},
                      "verify": {"kind": "ok"},
                      "store_as": "write_plan",
                      "detail": "write the note plan (one source of "
                                "truth)"},
             "next": "write_project"},
            {"name": "write_project",
             "step": {"tool": "write_file",
                      "args": {"filepath": "{work_dir}/beat.mmp",
                               "content": "{project_xml}"},
                      "verify": {"kind": "ok"},
                      "store_as": "write_project",
                      "detail": "write the LMMS project file"},
             "next": "verify_daw_files"},
            {"name": "verify_daw_files",
             "step": {"read": "verify_daw_files", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "daw_files",
                      "detail": "re-read the note plan and project "
                                "file exactly as written"},
             "next": "render_backing"},
            {"name": "render_backing",
             "step": {"tool": "generate_beat",
                      "args": {"style": "{style}",
                               "bpm": "{bpm}",
                               "seconds": "{seconds}",
                               "output": "{output_wav}"},
                      "verify": {"kind": "ok"},
                      "store_as": "render",
                      "detail": "render the backing track (real "
                                "synthesis, real WAV)",
                      "stage": "app_ms"},
             "next": "verify_wav"},
            {"name": "verify_wav",
             "step": {"read": "verify_wav", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "wav",
                      "detail": "verify the WAV (exists, duration "
                                "matches, not silent)"},
             "next": "open_lmms"},
            {"name": "open_lmms",
             "step": {"tool": "run_command",
                      "args": {"command": "{lmms_command}",
                               "confirm": True,
                               "working_directory": "{work_dir}"},
                      "verify": {"kind": "ok"},
                      "store_as": "gui",
                      "detail": "open the project in LMMS",
                      "stage": "app_ms"},
             "next": "report"},
            {"name": "report", "step": None},
        ],
    },
    "migration": {
        "id": "migration",
        "phases": [
            {"name": "inventory",
             "step": {"read": "build_inventory", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "inventory",
                      "detail": "inventory the old PC (hash every "
                                "file)"},
             "next": "next_folder"},
            {"name": "next_folder",
             "step": {"read": "next_folder", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "folder",
                      "detail": "take the next folder to move"},
             "next": "copy_folder"},
            {"name": "copy_folder",
             "step": {"tool": "sync_folder",
                      "args": {"source": "{folder.source}",
                               "destination": "{folder.destination}"},
                      "verify": {"kind": "ok"},
                      "store_as": "copy",
                      "detail": "copy the folder"},
             "next": "verify_folder"},
            {"name": "verify_folder",
             "step": {"read": "verify_folder", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "verify",
                      "detail": "re-hash the copy against the "
                                "inventory"},
             "next": {"field": "folder.more", "equals": True,
                      "then": "next_folder", "else": "build_ledger"}},
            {"name": "build_ledger",
             "step": {"read": "build_migration_ledger", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "ledger",
                      "detail": "build the migration ledger"},
             "next": "write_ledger"},
            {"name": "write_ledger",
             "step": {"tool": "write_file",
                      "args": {"filepath":
                               "{new_root}/migrations/{run_id}.json",
                               "content": "{ledger.ledger_json}"},
                      "verify": {"kind": "ok"},
                      "store_as": "write_ledger",
                      "detail": "write the ledger JSON"},
             "next": "verify_ledger"},
            {"name": "verify_ledger",
             "step": {"read": "verify_migration_ledger", "args": {},
                      "verify": {"kind": "field_equals", "field": "ok",
                                 "value": True},
                      "store_as": "ledger_check",
                      "detail": "re-read the ledger JSON from disk"},
             "next": "report"},
            {"name": "report", "step": None},
        ],
    },
}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def proof_chain_reads(state: dict, context: dict) -> dict:
    """The reads table for the chain profiles.

    Reads are pure: they re-read artifacts from disk (or validate
    inputs) and never write, move, or launch anything. They close
    over ``state`` (the chain state) and ``context`` (the
    non-serialisable objects: the research ledger, the migration
    inventory).
    """
    def _read_text(path):
        try:
            return Path(str(path)).read_text(encoding="utf-8")
        except OSError as exc:
            return None

    def _stale(path):
        started = state.get("_chain_started_wall")
        if not isinstance(started, (int, float)):
            return False
        try:
            return Path(str(path)).stat().st_mtime < float(started)
        except OSError:
            return False

    def _stale_reason(path, label):
        return (f"the {label} at {path} predates this chain run, "
                "so it is a stale artifact from an earlier run, "
                "not proof this run produced it")

    def build_ledger(_args):
        try:
            built = build_research_writeup(
                state.get("topic", ""), state.get("sources"),
                state.get("claims"), state.get("job_folder", ""))
        except Exception as exc:  # noqa: BLE001 — a bad input halts
            return {"ok": False, "reason": str(exc)}
        if not built.get("ok"):
            return {"ok": False,
                    "reason": built.get("reason", "ledger failed")}
        context["ledger"] = built["ledger"]
        return {"ok": True, "doc": built["doc"],
                "source_ids": built["source_ids"],
                "claim_count": built["claim_count"]}

    def validate_ledger_read(_args):
        ledger = context.get("ledger")
        if ledger is None:
            return {"ok": False,
                    "reason": "no ledger was built before validation"}
        problems = validate_ledger(ledger)
        return {"ok": not problems, "problems": problems}

    def verify_writeup(_args):
        ledger = context.get("ledger")
        path = state.get("output_path", "")
        text = _read_text(path)
        if text is None:
            return {"ok": False,
                    "reason": f"the write-up at {path} cannot be read"}
        if ledger is None:
            return {"ok": False, "reason": "no ledger to verify against"}
        if _stale(path):
            return {"ok": False,
                    "reason": _stale_reason(path, "write-up")}
        expected = ("# " + (ledger.get("topic") or "Research") + "\n\n"
                    + render_claims(ledger) + "\n\n"
                    + render_sources_section(ledger))
        problems = []
        if text.strip() != expected.strip():
            problems.append(
                "the write-up on disk is not the document the "
                "ledger rendered (a claim, marker, or source was "
                "altered or added after generation)")
        for src in ledger["sources"]:
            marker = f"[{src['id']}]"
            if marker not in text:
                problems.append(f"{marker} is missing from the write-up")
            if src["locator"] not in text:
                problems.append(
                    f"{marker}'s locator is missing from the Sources "
                    "section")
        return {"ok": not problems, "problems": problems}

    def read_log_exit(args):
        log_path = args.get("log_path") or args.get("log") or ""
        text = _read_text(log_path)
        if text is None:
            return {"ok": False,
                    "reason": "the log file cannot be read"}
        if _stale(log_path):
            return {"ok": False,
                    "reason": _stale_reason(log_path, "run log")}
        matches = re.findall(r"VYUK_EXIT:(-?\d+)", text or "")
        if not matches:
            return {"ok": False,
                    "reason": "the run returned no exit code, so I "
                              "cannot tell whether it happened"}
        return {"ok": True, "exit": int(matches[-1])}

    def read_text_file(args):
        text = _read_text(args.get("path") or "")
        if text is None:
            return {"ok": False,
                    "reason": f"cannot read {args.get('path')}"}
        return {"ok": True, "text": text}

    def verify_stl(args):
        path = args.get("path") or ""
        try:
            spec = float(args.get("spec_height_mm")
                         if args.get("spec_height_mm") not in (None, "")
                         else state.get("spec_height_mm"))
        except (TypeError, ValueError):
            return {"ok": False,
                    "reason": "no spoken spec height to verify against"}
        try:
            data = Path(str(path)).read_bytes()
        except OSError:
            return {"ok": False,
                    "reason": f"no STL at {path}"}
        if _stale(path):
            return {"ok": False,
                    "reason": _stale_reason(path, "STL")}
        from .teach import stl_bounds
        measured = stl_bounds(data)
        if not measured.get("ok"):
            return {"ok": False, "reason": measured.get("reason", "")}
        height = measured["size_mm"]["z"]
        # "ok" means the STL was read and measured — NOT that the
        # height matches. A wrong height routes to the fix loop via
        # the branch on height_matches; making ok False here would
        # halt the chain before the branch is ever reached.
        matches = abs(height - spec) <= 0.5
        return {"ok": True, "height_matches": matches,
                "size_mm": measured["size_mm"],
                "triangles": measured["triangles"],
                "reason": "" if matches else
                            f"the part is {height} mm tall, not "
                            f"{spec} mm"}

    def verify_gcode(args):
        text = _read_text(args.get("path") or "")
        if text is None:
            return {"ok": False,
                    "reason": f"no G-code at {args.get('path')}"}
        if _stale(args.get("path") or ""):
            return {"ok": False,
                    "reason": _stale_reason(args.get("path"),
                                            "G-code")}
        layers = sum(1 for line in text.splitlines()
                     if line.startswith("G1 Z"))
        return {"ok": layers > 0, "layers": layers,
                "reason": "" if layers > 0 else
                            "the G-code has no layers"}

    def check_files(_args):
        paths = state.get("clip_paths") or []
        if isinstance(paths, str):
            try:
                paths = json.loads(paths)
            except ValueError:
                paths = [paths]
        if not isinstance(paths, list) or not paths:
            return {"ok": False, "missing": [], "files": 0,
                    "reason": "no clips were named to check"}
        missing = [p for p in paths
                   if not Path(str(p)).is_file()]
        return {"ok": not missing, "missing": missing,
                "files": len(paths),
                "reason": "" if not missing else
                "these clips do not exist as files: "
                + ", ".join(str(p) for p in missing)}

    def transcript_segments(_args):
        # W-80 (Wave 3d): the transcribe leg's bridge. A tool
        # step's outcome is {"ok", "result": "<handler JSON
        # string>", "error"} — dotted placeholders cannot reach
        # INTO that string, so this read parses the
        # transcribe_video result back into segments and hands
        # the silence-cut step a segments JSON string. The
        # segments live only in the result string (the chain
        # state holds the tool outcome, not the handler dict).
        outcome = state.get("transcript") or {}
        raw = outcome.get("result") if isinstance(outcome, dict) \
            else None
        if isinstance(raw, str):
            start = raw.find("{")
            end = raw.rfind("}")
            if start > 0 and end > start:
                raw = raw[start:end + 1]
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else None
        except ValueError:
            parsed = None
        segments = (parsed or {}).get("segments") \
            if isinstance(parsed, dict) else None
        if not isinstance(segments, list) or not segments:
            return {"ok": False, "segments": [], "segments_json": "[]",
                    "count": 0,
                    "reason": "the transcript has no segments to cut from"}
        for index, segment in enumerate(segments):
            if not isinstance(segment, dict):
                return {"ok": False, "segments": [],
                        "segments_json": "[]", "count": 0,
                        "reason": f"transcript segment {index} is "
                                  "not a segment record"}
            start = segment.get("start")
            end = segment.get("end")
            if isinstance(start, bool) or isinstance(end, bool) \
                    or not isinstance(start, (int, float)) \
                    or not isinstance(end, (int, float)) \
                    or not math.isfinite(float(start)) \
                    or not math.isfinite(float(end)) \
                    or float(start) < 0 or float(end) <= float(start):
                return {"ok": False, "segments": [],
                        "segments_json": "[]", "count": 0,
                        "reason": f"transcript segment {index} has "
                                  f"impossible times {start!r} to "
                                  f"{end!r}"}
        return {"ok": True, "segments": segments,
                "segments_json": json.dumps(segments),
                "count": len(segments)}

    def verify_otio(_args):
        job_dir = Path(str(state.get("job_dir") or ""))
        name = state.get("timeline_name") or "timeline"
        path = job_dir / f"{name}.otio"
        try:
            timeline = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"ok": False,
                    "reason": f"the OTIO at {path} cannot be read: {exc}"}
        if _stale(path):
            return {"ok": False,
                    "reason": _stale_reason(path, "OTIO timeline")}
        if not isinstance(timeline, dict) \
                or not isinstance(timeline.get("tracks"), list):
            return {"ok": False,
                    "reason": "the OTIO is not a timeline record "
                              "with tracks"}
        clips = 0
        total_s = 0.0
        problems = []
        for track in timeline.get("tracks", []):
            if not isinstance(track, dict) \
                    or not isinstance(track.get("children"), list):
                problems.append("a timeline track is not a track "
                                "record with children")
                continue
            for child in track.get("children", []):
                if not isinstance(child, dict):
                    problems.append("a timeline child is not a "
                                    "clip record")
                    continue
                clips += 1
                source_range = child.get("source_range")
                dur = source_range.get("duration_time") \
                    if isinstance(source_range, dict) else None
                if not isinstance(dur, dict):
                    problems.append("a clip has no duration record")
                    continue
                value = dur.get("value", 0)
                rate = dur.get("rate", 30) or 30
                if isinstance(value, bool) or isinstance(rate, bool) \
                        or not isinstance(value, (int, float)) \
                        or not isinstance(rate, (int, float)) \
                        or not math.isfinite(float(value)) \
                        or not math.isfinite(float(rate)) \
                        or float(value) <= 0 or float(rate) <= 0:
                    problems.append(
                        f"a clip has impossible duration {value!r} "
                        f"at rate {rate!r}")
                    continue
                total_s += float(value) / float(rate)
        target = state.get("target_seconds")
        if clips == 0:
            problems.append("the timeline has no clips")
        if target is not None:
            try:
                if abs(total_s - float(target)) > 0.5:
                    problems.append(
                        f"the timeline is {total_s:.1f} s, not "
                        f"{float(target):.1f} s")
            except (TypeError, ValueError):
                problems.append("the target duration is not a number")
        return {"ok": not problems, "clips": clips,
                "total_seconds": round(total_s, 2),
                "problems": problems}

    def verify_export(_args):
        path = Path(str(state.get("export_path") or ""))
        if not path.is_file() or path.stat().st_size == 0:
            return {"ok": False,
                    "reason": f"no non-empty export at {path}"}
        if _stale(path):
            return {"ok": False,
                    "reason": _stale_reason(path, "export")}
        sidecar = state.get("export_duration_path")
        target = state.get("target_seconds")
        if target is None:
            otio = state.get("otio")
            if isinstance(otio, dict):
                target = otio.get("total_seconds")
        if not sidecar:
            return {"ok": False,
                    "reason": "the export duration cannot be "
                              "verified: no duration record was "
                              "supplied for the target"}
        if sidecar and target is not None:
            if _stale(sidecar):
                return {"ok": False,
                        "reason": _stale_reason(
                            sidecar, "export duration record")}
            try:
                got = float(Path(str(sidecar)).read_text(
                    encoding="utf-8").strip())
                tolerance = float(state.get("target_tolerance_s", 5.0))
                if not math.isfinite(got) or got <= 0:
                    return {"ok": False,
                            "reason": "the export duration record "
                                      f"is {got!r}, not a duration"}
                if abs(got - float(target)) > tolerance:
                    return {"ok": False, "duration_s": got,
                            "reason": f"the export is {got:.1f} s, not "
                                      f"{float(target):.1f} s"}
                return {"ok": True, "duration_s": got,
                        "path": str(path)}
            except (OSError, ValueError) as exc:
                return {"ok": False,
                        "reason": f"the export duration cannot be "
                                  f"read: {exc}"}
        return {"ok": False,
                "reason": "the export duration cannot be verified: "
                          "no target or timeline duration is known"}

    def compose_plan(_args):
        plan = state.get("plan")
        if isinstance(plan, str):
            try:
                plan = json.loads(plan)
            except ValueError as exc:
                return {"ok": False,
                        "reason": f"the note plan is not JSON: {exc}"}
        if not isinstance(plan, dict):
            return {"ok": False, "reason": "no note plan was supplied"}
        notes = plan.get("notes")
        if not isinstance(notes, list) or not notes:
            return {"ok": False,
                    "reason": "the note plan has no notes"}
        for i, note in enumerate(notes):
            if not isinstance(note, dict):
                return {"ok": False,
                        "reason": f"note {i} is not a note record"}
            pitch = note.get("pitch")
            if isinstance(pitch, bool) \
                    or not isinstance(pitch, int) \
                    or not 0 <= pitch <= 127:
                return {"ok": False,
                        "reason": f"note {i} has pitch {pitch!r} — "
                                  "MIDI pitches run 0-127"}
            if note.get("layer") not in ("melody", "bass", "drums",
                                         "pad", "hat"):
                return {"ok": False,
                        "reason": f"note {i} names unknown layer "
                                  f"{note.get('layer')!r}"}
            for field_name, minimum in (("start", 0),
                                        ("duration", 0)):
                if field_name not in note:
                    continue
                value = note.get(field_name)
                if isinstance(value, bool) \
                        or not isinstance(value, (int, float)) \
                        or not math.isfinite(float(value)) \
                        or float(value) < minimum \
                        or (field_name == "duration"
                            and float(value) == 0):
                    return {"ok": False,
                            "reason": f"note {i} has impossible "
                                      f"{field_name} {value!r}"}
            velocity = note.get("velocity")
            if velocity is not None and (
                    isinstance(velocity, bool)
                    or not isinstance(velocity, (int, float))
                    or not 0 <= float(velocity) <= 127):
                return {"ok": False,
                        "reason": f"note {i} has velocity "
                                  f"{velocity!r} outside 0-127"}
        bpm = plan.get("bpm", 92)
        if isinstance(bpm, bool) \
                or not isinstance(bpm, (int, float)) \
                or not math.isfinite(float(bpm)) \
                or not 20 <= float(bpm) <= 400:
            return {"ok": False,
                    "reason": f"the note plan bpm {bpm!r} is not "
                              "a tempo I can render"}
        return {"ok": True, "plan_json": json.dumps(plan),
                "notes": len(notes), "bpm": bpm}

    def verify_daw_files(_args):
        work_dir = Path(str(state.get("work_dir") or ""))
        plan_path = work_dir / "note_plan.json"
        project_path = work_dir / "beat.mmp"
        problems = []
        plan_text = _read_text(plan_path)
        if plan_text is None:
            problems.append(f"the note plan at {plan_path} cannot "
                            "be read")
        elif _stale(plan_path):
            problems.append(_stale_reason(plan_path, "note plan"))
        else:
            try:
                written_plan = json.loads(plan_text)
            except ValueError:
                written_plan = None
                problems.append("the note plan on disk is not JSON")
            expected_plan = state.get("plan")
            if isinstance(expected_plan, dict) \
                    and "plan_json" in expected_plan:
                try:
                    expected_plan = json.loads(
                        expected_plan["plan_json"])
                except (ValueError, TypeError):
                    expected_plan = None
            if isinstance(expected_plan, str):
                try:
                    expected_plan = json.loads(expected_plan)
                except ValueError:
                    expected_plan = None
            if written_plan is not None \
                    and written_plan != expected_plan:
                problems.append(
                    "the note plan on disk is not the plan that "
                    "was composed")
        project_text = _read_text(project_path)
        if project_text is None or not project_text.strip():
            problems.append(f"the project file at {project_path} "
                            "is missing or empty")
        elif _stale(project_path):
            problems.append(_stale_reason(project_path,
                                          "project file"))
        elif project_text != str(state.get("project_xml") or ""):
            problems.append(
                "the project file on disk is not the project "
                "that was supplied")
        return {"ok": not problems, "problems": problems}

    def verify_wav(_args):
        path = Path(str(state.get("output_wav") or ""))
        if not path.is_file() or path.stat().st_size == 0:
            return {"ok": False,
                    "reason": f"no non-empty WAV at {path}"}
        if _stale(path):
            return {"ok": False,
                    "reason": _stale_reason(path, "WAV")}
        try:
            with wave.open(str(path), "rb") as wav:
                frames = wav.getnframes()
                rate = wav.getframerate()
                width = wav.getsampwidth()
                duration = frames / rate if rate else 0.0
                raw = wav.readframes(frames)
        except (wave.Error, OSError) as exc:
            return {"ok": False,
                    "reason": f"the WAV cannot be read: {exc}"}
        peak = 0
        if raw and width == 1:
            peak = max((abs(byte - 128) for byte in raw), default=0)
        elif raw and width in (2, 4):
            import struct as _struct
            code = "h" if width == 2 else "i"
            count = len(raw) // width
            samples = _struct.unpack(
                f"<{count}{code}", raw[:count * width])
            peak = max((abs(s) for s in samples), default=0)
        elif raw and width == 3:
            peak = 0
            for offset in range(0, len(raw) - 2, 3):
                value = int.from_bytes(
                    raw[offset:offset + 3], "little", signed=True)
                peak = max(peak, abs(value))
        wanted = state.get("seconds")
        problems = []
        if peak == 0:
            problems.append("the WAV is silent")
        if wanted is not None:
            try:
                # generate_beat snaps to whole bars, so the render
                # may come up to one bar short of the request (one
                # bar = 4 beats = 240/bpm seconds) — that is the
                # tool's documented behaviour, not a short render.
                bpm = 92
                plan = state.get("plan")
                if isinstance(plan, dict):
                    bpm = plan.get("bpm", state.get("bpm", 92))
                else:
                    bpm = state.get("bpm", 92)
                bar_s = 240.0 / float(bpm or 92)
                if duration < float(wanted) - bar_s - 0.05:
                    problems.append(
                        f"the WAV is {duration:.1f} s, shorter than "
                        f"the requested {float(wanted):.1f} s even "
                        "allowing one bar of snap")
                if duration > float(wanted) + 10.0:
                    problems.append(
                        f"the WAV is {duration:.1f} s, far longer "
                        "than requested")
            except (TypeError, ValueError):
                pass
        return {"ok": not problems, "duration_s": round(duration, 2),
                "peak": peak, "problems": problems}

    def build_inventory(_args):
        old_root = Path(str(state.get("old_root") or ""))
        folders = state.get("folders") or []
        if isinstance(folders, str):
            try:
                folders = json.loads(folders)
            except ValueError:
                folders = [folders]
        if not old_root.is_dir():
            return {"ok": False,
                    "reason": f"no old PC root at {old_root}"}
        if not isinstance(folders, list) or not folders:
            return {"ok": False,
                    "reason": "no folders were named to migrate"}
        names = []
        for folder in folders:
            name = str(folder).replace("\\", "/").strip("/")
            parts = name.split("/") if name else []
            if not name or name.startswith("/") or ":" in parts[0] \
                    or any(part in ("", ".", "..") for part in parts):
                return {"ok": False,
                        "reason": f"folder {folder!r} is not a "
                                  "relative folder inside the old PC"}
            if name in names:
                return {"ok": False,
                        "reason": f"folder {name} was named twice"}
            for other in names:
                if name.startswith(other + "/") \
                        or other.startswith(name + "/"):
                    return {"ok": False,
                            "reason": f"folders {other} and {name} "
                                      "overlap, so files would be "
                                      "copied twice"}
            names.append(name)
        inventory = {}
        inventory_dirs = set()
        total = 0
        for name in names:
            base = old_root / name
            if base.is_symlink() or not base.is_dir():
                return {"ok": False,
                        "reason": f"no folder {name} on the old PC"}
            inventory_dirs.add(name)
            for path in sorted(base.rglob("*")):
                rel = path.relative_to(old_root).as_posix()
                if path.is_symlink():
                    return {"ok": False,
                            "reason": f"{rel} is a link; migration "
                                      "will not guess whether to "
                                      "copy the link or its target"}
                if path.is_dir():
                    inventory_dirs.add(rel)
                elif path.is_file():
                    try:
                        inventory[rel] = _sha256_file(path)
                    except OSError as exc:
                        return {"ok": False,
                                "reason": f"{rel} cannot be read "
                                          f"for the inventory: {exc}"}
                    total += 1
        context["inventory"] = inventory
        context["inventory_dirs"] = inventory_dirs
        state["folder_list"] = names
        state["folder_index"] = 0
        return {"ok": True, "files": total, "folders": len(names)}

    def next_folder(_args):
        folders = state.get("folder_list") or []
        index = int(state.get("folder_index") or 0)
        if index >= len(folders):
            return {"ok": False, "reason": "no more folders to move"}
        folder = folders[index]
        state["folder_index"] = index + 1
        return {"ok": True, "folder": folder,
                "source": str(Path(str(state.get("old_root"))) / folder),
                "destination": str(
                    Path(str(state.get("new_root"))) / folder),
                "more": index + 1 < len(folders)}

    def verify_folder(_args):
        folder = (state.get("folder") or {}).get("folder")
        inventory = context.get("inventory") or {}
        inventory_dirs = context.get("inventory_dirs") or set()
        if not folder:
            return {"ok": False, "reason": "no folder was copied"}
        folder = str(folder).replace("\\", "/").strip("/")
        new_root = Path(str(state.get("new_root")))
        destination = new_root / folder
        mismatches = []
        if not destination.is_dir():
            mismatches.append(f"{folder} is missing from the copy")
        count = 0
        expected = {}
        for rel, digest in sorted(inventory.items()):
            rel_posix = str(rel).replace("\\", "/")
            if not rel_posix.startswith(folder + "/") \
                    and rel_posix != folder:
                continue
            count += 1
            expected[rel_posix] = digest
            copied = new_root / rel_posix
            if copied.is_symlink() or not copied.is_file():
                mismatches.append(f"{rel_posix} is missing from "
                                  "the copy")
                continue
            try:
                copied_digest = _sha256_file(copied)
            except OSError as exc:
                mismatches.append(f"{rel_posix} cannot be read "
                                  f"in the copy: {exc}")
                continue
            if copied_digest != digest:
                mismatches.append(f"{rel_posix} differs from the "
                                  "original")
        for rel_dir in sorted(inventory_dirs):
            rel_posix = str(rel_dir).replace("\\", "/")
            if rel_posix == folder \
                    or rel_posix.startswith(folder + "/"):
                if not (new_root / rel_posix).is_dir():
                    mismatches.append(
                        f"folder {rel_posix} is missing from the copy")
        if destination.is_dir():
            for path in sorted(destination.rglob("*")):
                if path.is_symlink():
                    rel = path.relative_to(new_root).as_posix()
                    mismatches.append(
                        f"{rel} is a link in the copy, not a "
                        "migrated file")
                elif path.is_file():
                    rel = path.relative_to(new_root).as_posix()
                    if rel not in expected:
                        mismatches.append(
                            f"{rel} is in the copy but was not in "
                            "the inventory (stale or extra file)")
        return {"ok": not mismatches, "files": count,
                "mismatches": mismatches,
                "reason": "; ".join(mismatches)}

    def build_migration_ledger(_args):
        inventory = context.get("inventory") or {}
        ledger = {
            "run_id": state.get("run_id", ""),
            "old_root": str(state.get("old_root", "")),
            "new_root": str(state.get("new_root", "")),
            "folders": state.get("folder_list") or [],
            "files": len(inventory),
            "verified": True,
        }
        return {"ok": True, "ledger_json": json.dumps(ledger, indent=2),
                "files": len(inventory)}

    def verify_migration_ledger(_args):
        path = (Path(str(state.get("new_root") or "")) / "migrations"
                / f"{state.get('run_id', '')}.json")
        text = _read_text(path)
        if text is None:
            return {"ok": False,
                    "reason": f"the migration ledger at {path} "
                              "cannot be read"}
        if _stale(path):
            return {"ok": False,
                    "reason": _stale_reason(path, "migration ledger")}
        try:
            ledger = json.loads(text)
        except ValueError:
            return {"ok": False,
                    "reason": "the migration ledger on disk is "
                              "not JSON"}
        inventory = context.get("inventory") or {}
        problems = []
        if not isinstance(ledger, dict):
            problems.append("the migration ledger is not a record")
        else:
            if ledger.get("run_id") != state.get("run_id", ""):
                problems.append("the ledger run id does not match")
            if ledger.get("folders") != (state.get("folder_list")
                                         or []):
                problems.append("the ledger folders do not match "
                                "the folders migrated")
            if ledger.get("files") != len(inventory):
                problems.append("the ledger file count does not "
                                "match the inventory")
            if ledger.get("verified") is not True:
                problems.append("the ledger does not record "
                                "verification")
        return {"ok": not problems, "problems": problems}

    return {
        "build_ledger": build_ledger,
        "validate_ledger_read": validate_ledger_read,
        "verify_writeup": verify_writeup,
        "read_log_exit": read_log_exit,
        "read_text_file": read_text_file,
        "verify_stl": verify_stl,
        "verify_gcode": verify_gcode,
        "check_files": check_files,
        "transcript_segments": transcript_segments,
        "verify_otio": verify_otio,
        "verify_export": verify_export,
        "compose_plan": compose_plan,
        "verify_daw_files": verify_daw_files,
        "verify_wav": verify_wav,
        "build_inventory": build_inventory,
        "next_folder": next_folder,
        "verify_folder": verify_folder,
        "build_migration_ledger": build_migration_ledger,
        "verify_migration_ledger": verify_migration_ledger,
    }


def _coerce_args(tool: str, args: dict) -> dict:
    """Restore declared types after profile substitution.

    A profile is data: ``{placeholders}`` substitute as strings,
    so ``"{bpm}"`` arrives as ``"92"`` where the tool declares an
    integer. The funnel refuses a mistyped arg (rightly), so the
    chain layer coerces each arg to its declared type — but only
    when the string parses cleanly as that type; anything else is
    left alone for the funnel to refuse honestly.
    """
    try:
        from ..funnel.tools_registry import tools as _registry
        decls = {d["name"]: d for d in _registry.get_declarations()}
        props = (decls.get(tool) or {}).get("parameters", {}).get(
            "properties", {})
    except Exception:  # noqa: BLE001 — no declarations: pass through
        return dict(args)
    coerced = dict(args)
    for key, value in list(coerced.items()):
        spec = props.get(key) or {}
        kind = spec.get("type")
        if not isinstance(value, str):
            continue
        try:
            if kind == "integer" and re.fullmatch(r"[+-]?\d+", value):
                coerced[key] = int(value)
            elif kind == "number" and re.fullmatch(
                    r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", value):
                coerced[key] = float(value)
            elif kind == "boolean" and value in ("true", "false"):
                coerced[key] = value == "true"
        except (TypeError, ValueError):
            continue
    return coerced


def _chain_executor(tool: str, args: dict) -> dict:
    """The chain executor: funnel for real tools, direct for the
    bugfix gates (see the module note above). The gates live in
    this module, so no import is needed to call them."""
    if tool == "fix_failing_test":
        action = (args or {}).get("action", "")
        if action == "reproduce":
            return reproduce_test(args.get("test", ""),
                                  args.get("repo_path", ""),
                                  args.get("test_file"))
        if action == "verify_fix":
            return verify_test_fix(
                args.get("test", ""), args.get("repo_path", ""),
                args.get("test_file"), args.get("suspect_files"),
                args.get("before_failures"))
        return {"ok": False,
                "reason": f"unknown fix_failing_test action {action!r}"}
    from ..w8_wiring_funnel import funnel_tool_executor
    outcome = funnel_tool_executor(
        tool, _coerce_args(tool, dict(args or {})))
    if tool == "run_command" and outcome.get("ok"):
        text = str(outcome.get("result") or "")
        exit_match = re.match(r"Exit code (-?\d+):", text)
        if exit_match and int(exit_match.group(1)) != 0:
            return {"ok": False, "result": text,
                    "error": f"the command exited with code "
                             f"{exit_match.group(1)}: "
                             f"{text[:300]}"}
        for prefix in ("Command timed out", "Could not run command",
                       "No command given"):
            if text.startswith(prefix):
                return {"ok": False, "result": text,
                        "error": text[:300]}
    return outcome


_CHAIN_REQUIRED = {
    "research": ("topic", "sources", "claims", "output_path"),
    "bugfix": ("test", "repo_path", "suspect_files", "fixed_path",
               "fixed_content"),
    "fusion": ("work_dir", "script_name", "script", "stl_name",
               "spec_height_mm", "fusion_command", "fixed_script",
               "slice_command", "gcode_name"),
    "video_edit": ("work_dir", "resolve_import_command",
                   "resolve_export_command", "export_path"),
    "daw": ("work_dir", "plan", "project_xml", "style", "bpm",
            "seconds", "output_wav", "lmms_command"),
    "migration": ("old_root", "new_root", "folders", "run_id"),
}

_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _validate_chain_inputs(chain_id: str, state: dict) -> None:
    missing = []
    for key in _CHAIN_REQUIRED.get(chain_id, ()):
        value = state.get(key)
        if value is None or value == "" or value == []:
            if key == "fixed_content" and value == "":
                continue
            missing.append(key)
    if chain_id == "video_edit":
        if state.get("transcribe_first"):
            if not state.get("video_path"):
                missing.append("video_path")
        else:
            for key in ("clip_paths", "keep_ranges", "job_dir",
                        "timeline_name"):
                if not state.get(key):
                    missing.append(key)
    if missing:
        raise ValueError(
            f"the {chain_id} chain is missing required inputs: "
            + ", ".join(sorted(set(missing)))
            + " - nothing was run")
    for key in ("script_name", "stl_name", "gcode_name",
                "timeline_name", "run_id"):
        value = state.get(key)
        if value is not None and not _SAFE_NAME_RE.match(str(value)):
            raise ValueError(
                f"the {chain_id} chain input {key}={value!r} is "
                "not a plain file name - nothing was run")
    for key in ("work_dir", "output_path", "repo_path", "fixed_path",
                "old_root", "new_root", "export_path", "output_wav",
                "job_dir", "video_path"):
        value = state.get(key)
        if isinstance(value, str) and re.search(
                r"\{[A-Za-z_][A-Za-z0-9_.]*\}", value):
            raise ValueError(
                f"the {chain_id} chain input {key} still contains "
                f"an unresolved placeholder: {value!r} - nothing "
                "was run")
    for key in ("spec_height_mm", "target_seconds", "bpm",
                "seconds"):
        value = state.get(key)
        if value is None:
            continue
        if isinstance(value, bool) \
                or not isinstance(value, (int, float)) \
                or not math.isfinite(float(value)) \
                or float(value) <= 0:
            raise ValueError(
                f"the {chain_id} chain input {key}={value!r} is "
                "not a positive number - nothing was run")
    if chain_id == "bugfix":
        suspects = state.get("suspect_files") or []
        if isinstance(suspects, str):
            try:
                suspects = _as_list(suspects, "suspect_files")
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
        fixed = str(state.get("fixed_path") or "").replace("\\", "/")
        fixed_name = fixed.rsplit("/", 1)[-1]
        if fixed_name.startswith("test_") \
                or fixed_name.endswith("_test.py"):
            raise ValueError(
                "the bugfix chain fix may not edit a test file "
                f"({fixed_name}) - nothing was run")
        allowed = {str(item).replace("\\", "/").lstrip("./")
                   for item in suspects}
        repo = str(state.get("repo_path") or "").replace("\\", "/")
        relative = fixed
        if repo and fixed.startswith(repo.rstrip("/") + "/"):
            relative = fixed[len(repo.rstrip("/")) + 1:]
        if relative not in allowed and fixed_name not in {
                item.rsplit("/", 1)[-1] for item in allowed}:
            raise ValueError(
                "the bugfix chain fixed_path is not one of the "
                "suspect files - nothing was run")
    if chain_id == "migration":
        folders = state.get("folders")
        if isinstance(folders, str):
            try:
                folders = json.loads(folders)
            except ValueError:
                folders = [folders]
        if not isinstance(folders, list) or not folders:
            raise ValueError(
                "the migration chain needs a non-empty folders "
                "list - nothing was run")


def run_proof_chain(chain_id: str, inputs, *, executor=None,
                    stop_check=None, max_steps=None) -> dict:
    """Run one production chain profile through ``live_chain``.

    Returns status, steps_completed, reason, step_results,
    latency_ms, profile_log and final state. Required inputs are
    validated before any step runs.
    """
    profile = CHAIN_PROFILES.get(chain_id)
    if profile is None:
        raise ValueError(
            f"unknown proof chain {chain_id!r} — known chains: "
            + ", ".join(sorted(CHAIN_PROFILES)))
    if not isinstance(inputs, dict):
        raise ValueError("a proof chain needs its inputs as a dict")
    state = dict(inputs)
    if chain_id == "video_edit":
        if "transcribe_first" not in state:
            state["transcribe_first"] = (
                "keep_ranges" not in state
                and bool(state.get("video_path")))
        if state.get("transcribe_first"):
            if not state.get("clip_paths") and state.get("video_path"):
                state["clip_paths"] = [state["video_path"]]
            if not state.get("job_dir") and state.get("video_path"):
                _first = Path(str(state["video_path"]))
                state["job_dir"] = str(
                    _first.parent / ("vyuk-job-" + _first.stem))
            state["timeline_name"] = "silence-cut"
    _validate_chain_inputs(chain_id, state)
    if max_steps is None:
        if chain_id == "migration":
            folders = state.get("folders") or []
            if isinstance(folders, str):
                try:
                    folders = json.loads(folders)
                except ValueError:
                    folders = [folders]
            max_steps = 20 + 3 * max(1, len(folders))
        else:
            max_steps = 100
    state["_chain_started_wall"] = time.time()
    context: dict = {}
    reads = proof_chain_reads(state, context)
    tools = set()
    for phase in profile["phases"]:
        step = phase.get("step")
        if isinstance(step, dict) and isinstance(step.get("tool"), str):
            tools.add(step["tool"])
    started = time.monotonic()
    result = live_chain(
        profile_builder(profile), executor or _chain_executor, state,
        reads=reads, available_tools=sorted(tools),
        stop_check=stop_check, max_steps=max_steps)
    latency_ms = round((time.monotonic() - started) * 1000.0, 1)
    public_state = {k: v for k, v in state.items()
                    if not k.startswith("_")}
    return {"status": result.status,
            "steps_completed": result.steps_completed,
            "reason": result.reason,
            "step_results": result.step_results,
            "latency_ms": latency_ms,
            "profile_log": list(state.get("_profile_log") or []),
            "state": public_state}
