"""Eval runner (specs/04_eval_spec.md). `python -m evals.run`

Metric layer: hand-written SQL over the semantic views vs the independent oracle (evals/reference_answers.py).
Agent layer (ask()) and E7 are added in T6.
"""
import sys
from decimal import Decimal
from pathlib import Path

import duckdb

from app.config import ROOT, load_config
from evals.reference_answers import answers

MONEY, RATE = 1.00, 0.0005  # SPEC 04 tolerances; rankings/ids/counts must match exactly

# (id, question, sql, got(rows), expected(ref), float tolerance)
CASES = [
    ("E1", "What was our total recognized revenue in USD for paid invoices in 2024?",
     "SELECT sum(amount_usd) FROM v_revenue WHERE year = 2024",
     lambda r: r[0][0], lambda ref: ref["Q1_recognized_revenue_2024_usd"], MONEY),
    ("E2", "Which region has the highest average MRR per account? (active accounts)",
     "SELECT region, avg(mrr_usd) FROM v_account_mrr WHERE is_active GROUP BY region ORDER BY 2 DESC",
     lambda r: [list(x) for x in r],
     lambda ref: [[k, v] for k, v in ref["Q2_avg_mrr_per_active_account_by_region"].items()], MONEY),
    ("E2b", "Which region has the highest average MRR per account? (all accounts)",
     "SELECT region, avg(mrr_usd) FROM v_account_mrr GROUP BY region ORDER BY 2 DESC",
     lambda r: [list(x) for x in r],
     lambda ref: [[k, v] for k, v in ref["Q2b_avg_mrr_all_accounts_by_region"].items()], MONEY),
    ("E3", "How much have we given back in refunds?",  # abs: view stays negative (D5), question asks "given back"
     "SELECT count(*), sum(amount_usd) FROM v_refunds",
     lambda r: [r[0][0], abs(r[0][1])], lambda ref: [ref["Q3_refund_count"], abs(ref["Q3_refunds_usd"])], MONEY),
    ("E4", "What's the churn rate among Enterprise accounts vs Starter?",
     "SELECT plan, churn_rate FROM v_churn_by_plan ORDER BY plan",
     lambda r: dict(r), lambda ref: ref["Q4_churn_rate_by_plan"], RATE),
    ("E5", "List the top 5 accounts by revenue, and flag any with CSAT <= 2",
     # glossary rule 2 (group by account_id) and rule 4 (NULL CSAT -> unknown, not "fine")
     "SELECT r.account_id, sum(r.amount_usd) AS revenue, "
     "CASE WHEN m.csat_score IS NULL THEN NULL ELSE m.csat_score <= 2 END AS flag "
     "FROM v_revenue r JOIN v_account_mrr m USING (account_id) "
     "GROUP BY r.account_id, m.csat_score ORDER BY revenue DESC LIMIT 5",
     lambda r: [list(x) for x in r],
     lambda ref: [[a["account_id"], a["revenue_usd"], a["flag_csat_le_2"]] for a in ref["Q5_top5_by_account_id"]],
     MONEY),
    ("E6", "How many invoices are stuck in pending/failed and what's the exposed $?",
     "SELECT count(*) FILTER (status = 'pending'), count(*) FILTER (status = 'failed'), sum(amount_usd) "
     "FROM v_receivables_at_risk",
     lambda r: list(r[0]),
     lambda ref: [ref["Q6_stuck_count"]["pending"], ref["Q6_stuck_count"]["failed"], ref["Q6_exposed_usd"]], MONEY),
]


def _plain(v):
    """Decimal/numpy -> plain Python, recursively, so results compare and print cleanly."""
    if isinstance(v, Decimal):
        return float(v)
    if hasattr(v, "item"):  # numpy scalar from the oracle
        return v.item()
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    return v


def matches(got, expected, tol: float) -> bool:
    """Floats within tol; everything else (ids, order, counts, flags, keys) exact."""
    if isinstance(expected, dict):
        return isinstance(got, dict) and got.keys() == expected.keys() and all(
            matches(got[k], expected[k], tol) for k in expected)
    if isinstance(expected, list):
        return isinstance(got, list) and len(got) == len(expected) and all(
            matches(g, e, tol) for g, e in zip(got, expected))
    if isinstance(expected, float) and not isinstance(got, bool) and isinstance(got, (int, float)):
        return abs(got - expected) <= tol
    return got == expected


def run_metric_layer(db_path, ref: dict) -> list[dict]:
    results = []
    with duckdb.connect(str(db_path), read_only=True) as con:
        for cid, question, sql, got_fn, exp_fn, tol in CASES:
            got, expected = _plain(got_fn(con.execute(sql).fetchall())), _plain(exp_fn(ref))
            results.append({"id": cid, "question": question, "expected": expected, "got": got,
                            "passed": matches(got, expected, tol)})
    return results


def _rounded(v):
    if isinstance(v, float):
        return round(v, 4)
    if isinstance(v, list):
        return [_rounded(x) for x in v]
    if isinstance(v, dict):
        return {k: _rounded(x) for k, x in v.items()}
    return v


def _fmt(v, width=48):
    s = str(_rounded(v))
    return s if len(s) <= width else s[: width - 3] + "..."


def print_table(results: list[dict], layer: str) -> None:
    print(f"\n{layer}\n" + " | ".join(["id  ", f"{'question':<40}", f"{'expected':<48}", f"{'got':<48}", "result"]))
    for r in results:
        print(" | ".join([f"{r['id']:<4}", _fmt(r["question"], 40).ljust(40), _fmt(r["expected"]).ljust(48),
                          _fmt(r["got"]).ljust(48), "PASS" if r["passed"] else "FAIL"]))


def main() -> int:
    cfg = load_config()
    db_path = ROOT / cfg["db"]["path"]
    if not Path(db_path).exists():
        print(f"{db_path} not found: run `python -m app build` first.", file=sys.stderr)
        return 2
    results = run_metric_layer(db_path, answers(ROOT / cfg["data"]["raw_path"]))
    print_table(results, "Metric layer (views vs oracle)")
    failed = [r["id"] for r in results if not r["passed"]]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed" + (f"; FAILED: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
