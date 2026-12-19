"""Agent-layer grading + runner logic (SPEC 04). No LLM: canned rows / canned Answers."""
import pytest

from app.agent import Answer
from app.config import ROOT, load_config
from evals.reference_answers import answers
from evals.run import (AGENT_CASES, E1_NOTE, _grade_e1, _grade_e2, _grade_e3, _grade_e4, _grade_e6, _grade_top5,
                       outcome, run_agent_layer, unexpected_failures)


@pytest.fixture(scope="module")
def ref():
    return answers(ROOT / load_config()["data"]["raw_path"])


def test_e1_net_passes_gross_fails_with_reason(ref):
    assert _grade_e1([{"revenue": 27_823_962.70}], ref)[0]  # within $1, any column name
    assert _grade_e1([{"x": 29_595_624.38}], ref) == (False, "returned paid-only gross")


def test_e2_first_row_region(ref):
    assert _grade_e2([{"region": "APAC", "avg": 6147.3}, {"region": "NA", "avg": 5632.8}], ref)[0]
    assert not _grade_e2([{"region": "NA"}, {"region": "APAC"}], ref)[0]


def test_e3_ignores_sign(ref):  # D5: the view is negative, the question says "given back"
    assert _grade_e3([{"total_refunds_usd": -8_200_645.87}], ref)[0]
    assert _grade_e3([{"refunded": 8_200_645.87, "n": 292}], ref)[0]
    assert not _grade_e3([{"refunded": 8_100_000.00}], ref)[0]


def test_e4_fraction_or_percent(ref):
    assert _grade_e4([{"plan": "enterprise", "churn_rate": 0.21923}, {"plan": "starter", "churn_rate": 0.18805}], ref)[0]
    assert _grade_e4([{"plan": "Enterprise", "pct": 21.92}, {"plan": "Starter", "pct": 18.81}], ref)[0]
    assert not _grade_e4([{"plan": "enterprise", "churn_rate": 0.25}, {"plan": "starter", "churn_rate": 0.18805}], ref)[0]


def _top5_rows(ref, csat_first=None, csat_second=2):
    rows = [{"account_id": a["account_id"], "revenue": a["revenue_usd"], "csat": 5}
            for a in ref["Q5_top5_by_account_id"]]
    rows[0]["csat"], rows[1]["csat"] = csat_first, csat_second
    return rows


def test_top5_correct(ref):  # glossary rules 2 and 4
    assert _grade_top5(_top5_rows(ref), ref)[0]


def test_top5_unknown_csat_must_not_look_fine(ref):  # glossary rule 4
    assert not _grade_top5(_top5_rows(ref, csat_first=5), ref)[0]


def test_top5_wrong_order_or_name_grouping_fails(ref):
    rows = _top5_rows(ref)
    assert not _grade_top5([rows[1], rows[0], *rows[2:]], ref)[0]
    by_name = [{"account_name": "Oscorp Industries", "revenue": 1_907_296.25}]  # E7's failure mode (D6)
    assert _grade_top5(by_name, ref) == (False, "ids: [None]")


def test_e6_total_or_split_counts(ref):
    assert _grade_e6([{"n": 894, "exposed": 26_458_551.07}], ref)[0]
    assert _grade_e6([{"status": "pending", "n": 498, "usd": 1.0}, {"status": "failed", "n": 396,
                                                                    "usd": 26_458_551.07}], ref)[0]
    assert not _grade_e6([{"n": 900, "exposed": 26_458_551.07}], ref)[0]


def test_outcomes():  # SPEC 04: XFAIL expected, XPASS reported, only FAIL is unexpected
    assert [outcome(p, x) for p, x in [(True, False), (False, False), (True, True), (False, True)]] == [
        "PASS", "FAIL", "XPASS", "XFAIL"]
    assert unexpected_failures([{"id": "E1", "outcome": "FAIL"}, {"id": "E7", "outcome": "XFAIL"},
                                {"id": "E2", "outcome": "XPASS"}]) == ["E1"]


def test_run_agent_layer_with_canned_answers(ref):
    canned = {
        AGENT_CASES[0][1]: [{"x": 29_595_624.38}],  # E1 -> gross -> FAIL with the agreed note
        AGENT_CASES[6][1]: [{"account_name": "Oscorp Industries", "revenue": 1.0}],  # E7 -> XFAIL
    }
    calls = []

    def fake_ask(question):
        calls.append(question)
        if question == AGENT_CASES[2][1]:
            return Answer(question, None, [], "no", "error", "LLMError: down", 5)
        return Answer(question, "SELECT 1", canned.get(question, []), "a", "ok", None, 10)

    results = {r["id"]: r for r in run_agent_layer(ref, ask_fn=fake_ask)}
    assert calls[0] == "How many invoices are there?" and len(calls) == 8  # warm-up + 7 cases
    assert results["E1"]["outcome"] == "FAIL" and results["E1"]["note"] == E1_NOTE
    assert results["E3"]["outcome"] == "FAIL" and "status=error" in results["E3"]["got"]
    assert results["E7"]["outcome"] == "XFAIL" and "grouped by account_name" in results["E7"]["note"]
    assert results["E1"]["latency_ms"] == 10 and results["E1"]["sql"] == "SELECT 1"
