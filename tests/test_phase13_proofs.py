"""Phase 13 proofs — citation ledger, spreadsheet, bug-fix gates, trail.

Headless tests for ``core/brain/proof_chains.py``. The live_chain discipline
itself (verify-after-every-step, halt, N=3, confirm-gated start, stop word)
is proven by the Phase 10/9 proof suites; these tests prove the four
proofs' own verify logic.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.brain import proof_chains as pc  # noqa: E402


def test_ledger_markers_resolve_and_uncited_source_flagged():
    ledger = pc.new_research_ledger("quota", "research-quota")
    s1 = pc.add_source(ledger, "web", "https://example.test/quota",
                       "free tier is 250 requests a day")
    s2 = pc.add_source(ledger, "file", r"C:\notes\quota.md",
                       "our usage is about 40 a day")
    pc.add_claim(ledger, "The free tier allows 250 requests a day", [s1])
    problems = pc.validate_ledger(ledger)
    assert problems == [f"source {s2} collected but never cited and not "
                        f"marked consulted-only"]
    assert "[S1]" in pc.render_claims(ledger)
    assert "https://example.test/quota" in pc.render_sources_section(ledger)


def test_ledger_dangling_reference_and_empty_claim_refused():
    ledger = pc.new_research_ledger("t", "j")
    pc.add_source(ledger, "web", "https://example.test", "text")
    pc.add_claim(ledger, "Claim with a made-up source", ["S99"])
    assert any("S99" in p for p in pc.validate_ledger(ledger))
    try:
        pc.add_claim(ledger, "Claim with no source", [])
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("claim without a source-id must be refused")
    try:
        pc.add_source(ledger, "web", "https://example.test/walled", "  ")
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("empty source must never be ledgered")


def test_ledger_reverify_after_delete_cuts_the_claim():
    ledger = pc.new_research_ledger("t", "j")
    s1 = pc.add_source(ledger, "file", "/notes/a.md", "alpha holds")
    s2 = pc.add_source(ledger, "web", "https://example.test", "beta holds")
    pc.add_claim(ledger, "Alpha holds", [s1])
    pc.add_claim(ledger, "Beta holds", [s2])
    out = pc.reverify_after_delete(ledger, ["/notes/a.md"])
    assert len(out["kept"]) == 1 and len(out["cut"]) == 1
    assert out["cut"][0]["source_ids"] == [s2]
    assert "no longer exists" in out["cut"][0]["reason"]
    assert not pc.validate_ledger(ledger)


def test_spreadsheet_model_recomputes_and_workbook_writes(tmp_path):
    months = [f"2026-{m:02d}" for m in range(1, 13)]
    income = [3000] * 12
    outgoings = [2100, 2200, 2000, 2300, 2100, 2400,
                 2200, 2100, 2000, 2300, 2500, 2600]
    model = pc.build_budget_model(months, income, outgoings)
    expected = pc.expected_values(model)
    assert expected["total_income"] == 36000
    assert expected["total_outgoings"] == sum(outgoings)
    assert expected["closing_balance"] == 36000 - sum(outgoings)
    path = tmp_path / "budget.xlsx"
    pc.write_workbook(path, model)
    assert path.exists() and path.stat().st_size > 0
    formulas = pc.workbook_formula_strings(path)
    assert formulas["B14"] == "=SUM(B2:B13)"
    assert formulas["C14"] == "=SUM(C2:C13)"
    assert formulas["D2"] == "=B2-C2"
    assert formulas["D3"] == "=D2+B3-C3"
    series = pc.workbook_chart_series(path)
    assert len(series) == 1
    assert series[0]["values"] == "'Budget'!$C$2:$C$13"
    assert series[0]["categories"] == "'Budget'!$A$2:$A$13"


def test_spreadsheet_verify_needs_engine_values_and_catches_mismatch():
    model = pc.build_budget_model(["Jan", "Feb"], [100, 100], [40, 60])
    expected = pc.expected_values(model)
    # Shape A alone never passes: no engine values supplied.
    assert pc.verify_workbook("/nonexistent.xlsx", model, {}) != []
    # Engine values that match -> pass.
    assert pc.verify_workbook("/nonexistent.xlsx", model, expected) == []
    # The deliberate break: a SUM range that misses a month.
    broken = dict(expected)
    broken["total_outgoings"] = expected["total_outgoings"] - 60
    problems = pc.verify_workbook("/nonexistent.xlsx", model, broken)
    assert len(problems) == 1 and "total_outgoings" in problems[0]
    assert "100" in problems[0] or "40" in problems[0]


def test_bugfix_reproduce_gate_parses_failure():
    output = (
        "FAILED tests/test_x.py::test_streak_counts_today - assert 2 == 3\n"
        "  assert 2 == 3\n"
    )
    parsed = pc.parse_test_failure(output)
    assert parsed is not None
    assert parsed["test"] == "tests/test_x.py::test_streak_counts_today"
    assert parsed["assertion"]["left"] == "2"
    assert parsed["assertion"]["op"] == "=="
    assert parsed["assertion"]["right"] == "3"
    # A green run is not a bug: no failure parsed -> halt, never fix.
    assert pc.parse_test_failure("2 passed in 0.10s\n") is None


def test_bugfix_minimality_and_neighbour_gate():
    diff = ("diff --git a/core/x.py b/core/x.py\n"
            "diff --git a/core/unrelated.py b/core/unrelated.py\n")
    assert pc.check_minimal_diff(diff, ["core/x.py"]) == ["core/unrelated.py"]
    assert pc.check_minimal_diff(diff, ["core/x.py",
                                        "core/unrelated.py"]) == []
    before = {"tests/test_x.py::test_a", "tests/test_x.py::test_b",
              "tests/test_y.py::test_old"}
    after = {"tests/test_y.py::test_old"}
    gate = pc.compare_failure_sets(before, after,
                                   "tests/test_x.py::test_a")
    # Both named test and test_b left the failure set (test_b was fixed
    # by the same edit) and nothing new appeared -> the gate passes;
    # the record still shows test_b as additionally fixed, not hidden.
    assert gate["fixed"] and gate["pass"] is True
    # test_old is a pre-existing failure that stays failing — recorded,
    # not hidden, and not a new failure.
    assert gate["still_failing"] == ["tests/test_y.py::test_old"]
    after2 = {"tests/test_x.py::test_b", "tests/test_y.py::test_old",
              "tests/test_z.py::test_new"}
    gate2 = pc.compare_failure_sets(before, after2,
                                    "tests/test_x.py::test_a")
    assert gate2["fixed"] and gate2["new_failures"] == [
        "tests/test_z.py::test_new"]
    assert not gate2["pass"]


def test_booking_trail_gates_amounts_and_requires_reference():
    trail = pc.new_booking_trail({"hotel": "X", "nights": 2}, "booking-x")
    pc.record_option(trail, 120, "Hotel X", "free cancellation",
                     "https://example.test/h", "2026-12-05T10:00")
    assert "no money confirm" in pc.amounts_agree(trail)[0]
    pc.record_confirm(trail, "req-1", 120, "Hotel X", "yes, book it",
                      "2026-12-05T10:01")
    trail["pay_page_total"] = 120
    assert pc.amounts_agree(trail) == []
    # The most important verify: a moved total halts.
    trail["pay_page_total"] = 150
    assert any("HALT" in p for p in pc.amounts_agree(trail))
    trail["pay_page_total"] = 120
    trail["charged_amount"] = 120
    assert any("reference" in p for p in pc.amounts_agree(trail))
    trail["order_ref"] = "HX-12345"
    assert pc.amounts_agree(trail) == []
    text = pc.render_booking_trail(trail)
    assert "req-1" in text and "HX-12345" in text
    assert "card" in text.lower() and "never" in text.lower()
