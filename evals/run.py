"""Eval runner (specs/04_eval_spec.md). `python -m evals.run [--layer metric|agent|all]`

Metric layer: hand-written SQL over the semantic views vs the independent oracle (evals/reference_answers.py).
Agent layer: each question through ask(); its result ROWS are graded (the answer text is rounded, e.g. "$8.2M").
"""
import argparse
import datetime as dt
import re
import statistics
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
            passed = matches(got, expected, tol)
            results.append({"id": cid, "question": question, "expected": expected, "got": got,
                            "passed": passed, "outcome": "PASS" if passed else "FAIL"})
    return results


# ---------- agent layer: grade ask()'s rows, whatever the generated SQL named its columns ----------

ACC_ID = re.compile(r"ACC-\d+")


def _numbers(rows):
    return [v for r in rows for v in r.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]


def _has_money(rows, value, absolute=False) -> bool:
    """Some numeric cell within $1 of value (SPEC 04 tolerance); absolute=True ignores sign (refunds, D5)."""
    if absolute:
        return any(abs(abs(n) - abs(value)) <= MONEY for n in _numbers(rows))
    return any(abs(n - value) <= MONEY for n in _numbers(rows))


def _row_with(rows, text):
    """First row with a string cell equal to text (case-insensitive)."""
    return next((r for r in rows if any(isinstance(v, str) and v.lower() == text.lower() for v in r.values())), None)


def _has_rate(row, rate) -> bool:
    """A cell within 0.0005 of rate, as a fraction or as a percentage (21.92)."""
    nums = _numbers([row]) if row else []
    return any(abs(n - rate) <= RATE or abs(n - rate * 100) <= RATE * 100 for n in nums)


def _grade_e1(rows, ref):
    if _has_money(rows, ref["Q1_recognized_revenue_2024_usd"]):
        return True, "net revenue matches"
    if _has_money(rows, ref["Q1b_paid_only_gross_2024_usd"]):
        return False, "returned paid-only gross"
    return False, "no matching amount"


def _grade_e2(rows, ref):
    top = next(iter(ref["Q2_avg_mrr_per_active_account_by_region"]))
    first = [v for v in rows[0].values() if isinstance(v, str)] if rows else []
    return top in first, f"first row: {first[:1] or 'no rows'}"


def _grade_e3(rows, ref):
    ok = _has_money(rows, ref["Q3_refunds_usd"], absolute=True)
    return ok, "refund total matches (abs)" if ok else "no matching refund total"


def _grade_e4(rows, ref):
    rates = ref["Q4_churn_rate_by_plan"]
    ok = {plan: _has_rate(_row_with(rows, plan), rates[plan]) for plan in ("enterprise", "starter")}
    return all(ok.values()), f"rate matches: {ok}"


def _grade_top5(rows, ref):
    """E5/E7: account_id ranking exact; ACC-9893 CSAT unknown (NULL), not 'fine'; ACC-3142 flagged (glossary 4)."""
    expected = [a["account_id"] for a in ref["Q5_top5_by_account_id"]]
    ids = [next((v for v in r.values() if isinstance(v, str) and ACC_ID.fullmatch(v)), None) for r in rows]
    if ids[:5] != expected:
        return False, f"ids: {ids[:5]}"
    unknown, flagged = (_row_with(rows, a) for a in expected[:2])
    csat_unknown = any(v is None or (isinstance(v, str) and v.lower() == "unknown") for v in unknown.values())
    is_flagged = any(v is True or (isinstance(v, (int, float)) and not isinstance(v, bool) and v <= 2)
                     for v in flagged.values())
    return csat_unknown and is_flagged, f"ids match; {expected[0]} unknown={csat_unknown}, {expected[1]} flagged={is_flagged}"


def _grade_e6(rows, ref):
    counts = ref["Q6_stuck_count"]
    nums = _numbers(rows)
    count_ok = sum(counts.values()) in nums or all(c in nums for c in counts.values())
    money_ok = _has_money(rows, ref["Q6_exposed_usd"])
    return count_ok and money_ok, f"count={count_ok}, exposed $={money_ok}"


E1_NOTE = "FAIL: ambiguous wording ('paid invoices' vs recognized revenue); spec decision = net"


def _e7_note(detail: str) -> str:
    """Say why E7 failed this run; the documented risk is grouping by account_name (SPEC 04, D6)."""
    why = ("grouped by account_name, so no account_ids (D6 grain question for CloudNova)"
           if detail.startswith("ids: [None") else "account_ids in a different ranking; see SQL")
    return f"XFAIL (expected per SPEC 04): {why}"


# (id, question verbatim from SPEC 04, expected (display), grader(rows, ref), xfail, note(detail) shown on failure)
AGENT_CASES = [
    ("E1", "What was our total recognized revenue in USD for paid invoices in 2024?",
     lambda ref: f"net {ref['Q1_recognized_revenue_2024_usd']:,.2f}", _grade_e1, False,
     lambda d: E1_NOTE if d == "returned paid-only gross" else ""),
    ("E2", "Which region has the highest average MRR per account?",
     lambda ref: next(iter(ref["Q2_avg_mrr_per_active_account_by_region"])), _grade_e2, False, None),
    ("E3", "How much have we given back in refunds?",
     lambda ref: f"{abs(ref['Q3_refunds_usd']):,.2f} refunded", _grade_e3, False, None),
    ("E4", "What's the churn rate among Enterprise accounts vs Starter?",
     lambda ref: {k: ref["Q4_churn_rate_by_plan"][k] for k in ("enterprise", "starter")}, _grade_e4, False, None),
    ("E5", "List the top 5 accounts by revenue, and flag any with CSAT ≤ 2",
     lambda ref: [a["account_id"] for a in ref["Q5_top5_by_account_id"]], _grade_top5, False, None),
    ("E6", "How many invoices are stuck in pending/failed and what's the exposed $?",
     lambda ref: f"{sum(ref['Q6_stuck_count'].values())} / {ref['Q6_exposed_usd']:,.2f}", _grade_e6, False, None),
    ("E7", "Who are our top 5 customers by revenue?",  # SPEC 04: expected to fail (account_name grouping, D6)
     lambda ref: [a["account_id"] for a in ref["Q5_top5_by_account_id"]], _grade_top5, True, _e7_note),
]
WARMUP_QUESTION = "How many invoices are there?"


def outcome(passed: bool, xfail: bool) -> str:
    return {(True, False): "PASS", (False, False): "FAIL", (True, True): "XPASS", (False, True): "XFAIL"}[
        (passed, xfail)]


def run_agent_layer(ref: dict, ask_fn=None) -> list[dict]:
    """SPEC 04 agent layer. One untimed warm-up call (model load), then each case once."""
    if ask_fn is None:
        from app.agent import ask as ask_fn
    ask_fn(WARMUP_QUESTION)
    results = []
    for cid, question, exp_fn, grade, xfail, note in AGENT_CASES:
        answer = ask_fn(question)
        if answer.status == "ok":
            passed, detail = grade(answer.rows, ref)
        else:
            passed, detail = False, f"status={answer.status}: {answer.error or answer.answer}"
        result = outcome(passed, xfail)
        results.append({"id": cid, "question": question, "expected": _plain(exp_fn(ref)),
                        "got": detail, "passed": passed, "outcome": result,
                        "note": note(detail) if not passed and note else "",
                        "latency_ms": answer.latency_ms, "status": answer.status,
                        "sql": answer.sql, "answer": answer.answer})
    return results


def unexpected_failures(results: list[dict]) -> list[str]:
    """SPEC 04: exit non-zero only on FAIL (XFAIL is expected, XPASS is reported but fine)."""
    return [r["id"] for r in results if r["outcome"] == "FAIL"]


# ---------- reporting ----------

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


def latency_summary(results: list[dict]) -> str:
    lat = [r["latency_ms"] for r in results if "latency_ms" in r]
    return f"latency median {statistics.median(lat):,.0f} ms, max {max(lat):,} ms" if lat else ""


def print_table(results: list[dict], layer: str) -> None:
    agent = "latency_ms" in results[0]
    head = ["id  ", f"{'question':<40}", f"{'expected':<40}", f"{'got':<48}"] + (["  ms"] if agent else []) + ["result"]
    print(f"\n{layer}\n" + " | ".join(head))
    for r in results:
        cells = [f"{r['id']:<4}", _fmt(r["question"], 40).ljust(40), _fmt(r["expected"], 40).ljust(40),
                 _fmt(r["got"]).ljust(48)] + ([f"{r['latency_ms']:>5}"] if agent else []) + [r["outcome"]]
        print(" | ".join(cells))
        if r.get("note"):
            print(f"       {r['note']}")
    print(f"{sum(r['outcome'] in ('PASS', 'XPASS') for r in results)}/{len(results)} passed; "
          f"unexpected failures: {unexpected_failures(results) or 'none'}" +
          (f"; {latency_summary(results)}" if agent else ""))


def _md_cell(v) -> str:
    return str(_rounded(v)).replace("|", "\\|").replace("\n", " ")


def write_markdown(path, cfg: dict, sections: list[tuple[str, list[dict]]]) -> None:
    """Last run, committed for reviewers who can't run Ollama (T6 decision)."""
    llm = cfg["llm"]
    lines = ["# Eval results (last run)", "",
             f"Generated {dt.datetime.now():%Y-%m-%d %H:%M} by `python -m evals.run`. "
             f"LLM: `{llm['provider']}` / `{llm['model']}`. Spec: `specs/04_eval_spec.md`.", ""]
    for title, results in sections:
        agent = "latency_ms" in results[0]
        lines += [f"## {title}", "",
                  "| id | question | expected | got | " + ("latency ms | " if agent else "") + "result |",
                  "|---|---|---|---|" + ("---|" if agent else "") + "---|"]
        for r in results:
            lines.append(f"| {r['id']} | {_md_cell(r['question'])} | {_md_cell(r['expected'])} | {_md_cell(r['got'])} | "
                         + (f"{r['latency_ms']:,} | " if agent else "") + f"**{r['outcome']}** |")
        lines.append("")
        if agent:
            lines += [latency_summary(results), ""]
            for r in results:
                lines += [f"### {r['id']}: {r['outcome']}", ""]
                if r["note"]:
                    lines += [r["note"], ""]
                lines += [f"Answer: {r['answer']}", "", "```sql", r["sql"] or "-- no SQL", "```", ""]
    Path(path).write_text("\n".join(lines))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="evals.run")
    parser.add_argument("--layer", choices=["metric", "agent", "all"], default="all")
    parser.add_argument("--out", default=str(ROOT / "docs" / "eval_results.md"), help="markdown report path")
    args = parser.parse_args(argv)

    cfg = load_config()
    db_path = ROOT / cfg["db"]["path"]
    if not Path(db_path).exists():
        print(f"{db_path} not found: run `python -m app build` first.", file=sys.stderr)
        return 2
    ref = answers(ROOT / cfg["data"]["raw_path"])
    sections = []
    if args.layer in ("metric", "all"):
        sections.append(("Metric layer (views vs oracle)", run_metric_layer(db_path, ref)))
    if args.layer in ("agent", "all"):
        sections.append((f"Agent layer (ask() via {cfg['llm']['provider']}/{cfg['llm']['model']})",
                         run_agent_layer(ref)))
    for title, results in sections:
        print_table(results, title)
    if args.out:
        write_markdown(args.out, cfg, sections)
        print(f"\nwrote {args.out}")
    return 1 if any(unexpected_failures(r) for _, r in sections) else 0


if __name__ == "__main__":
    sys.exit(main())
