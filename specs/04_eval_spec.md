# 04 — Eval Spec

Runner: `python -m evals.run` prints a table `id | question | expected | got | PASS/FAIL` and exits non-zero on any unexpected failure.
Each case is checked at two layers:
- **Metric layer (deterministic):** query the view directly. This tests the pipeline and the business rules.
- **Agent layer:** `ask(question)`. This tests NL→SQL.

**Oracle:** expected values come from `evals/reference_answers.py`, an independent pandas implementation written from these specs and **not** importing pipeline code. Never copy expected values from pipeline output.

Tolerance: money ±$1.00; rates ±0.0005; rankings must match exactly.
The runner reads the built database at `db.path` and stops if it is missing (it never rebuilds silently). `--layer metric|agent|all` (default `all`); each run writes `docs/eval_results.md` (tables, generated SQL, answers, latency) for reviewers who can't run the LLM.

**Agent-layer grading (T6).** The answer text is rounded ("$8.2M refunded"), so it can't meet ±$1; grading uses the **rows** `ask()` returned, whatever the generated SQL called its columns: E1/E3/E6 money = some numeric cell within $1 (E3 by absolute value; E6 also needs 894, or 498 and 396); E2 = the first row's region is APAC; E4 = Enterprise and Starter rows within 0.0005 (a fraction or a percentage); E5/E7 = `account_id` order exact, ACC-9893's CSAT NULL/"unknown" (not fine) and ACC-3142 flagged. A non-`ok` status is a FAIL. Questions are used verbatim, one run each (the default provider uses `temperature: 0`), after one untimed warm-up call (model load). Each case reports latency, plus median and max.
**Outcomes:** PASS; FAIL (unexpected, exit 1); XFAIL (E7 failing, expected); XPASS (E7 passing: reported, not a failure). A failure note says why it failed: E1 failing with the gross amount → "FAIL: ambiguous wording ('paid invoices' vs recognized revenue); spec decision = net" (expected stays net; no prompt tuning). E2 is checked for active accounts (E2) and all accounts (E2b). E5's CSAT flag is true, false or unknown (NULL).

| ID | Question | Expected | Rules exercised |
|---|---|---|---|
| E1 | What was our total recognized revenue in USD for paid invoices in 2024? | **$27,823,962.36** (net of refunds). Paid-only gross = $29,595,624.38. | S3.3, S3.5 FX (assumption D7), S4 dedup, M1 |
| E2 | Which region has the highest average MRR per account? | **APAC** ($6,147.30 active accounts; also first on all accounts, $5,987.57) | S5 latest-invoice, M3 |
| E3 | How much have we given back in refunds? | **$8,200,645.87** across **292** invoices (compared as absolute values; the view stays negative) | D5 sign, M2 |
| E4 | What's the churn rate among Enterprise accounts vs Starter? | Enterprise **21.92%**, Starter **18.81%** (Pro 19.77%) | S3.9, S5, M4 |
| E5 | List the top 5 accounts by revenue, and flag any with CSAT ≤ 2 | ACC-9893 ($845,500.00, CSAT **unknown**), ACC-3142 ($764,777.50, **flag**), ACC-1214, ACC-6728, ACC-5719 | Glossary rules 2 and 4 |
| E6 | How many invoices are stuck in pending/failed and what's the exposed $? | **894** (498 pending + 396 failed), **$26,458,551.07** | M5 |
| E7 ⚠️ *expected to fail* | Who are our top 5 customers by revenue? | Same as E5 (by account_id) | See below |

## E7: the expected failure
"Customers" in plain English reads as company names, and the LLM is likely to `GROUP BY account_name`. That returns Oscorp Industries ($1.91M), a different list entirely, because the 200 names are spread across 3,815 account_ids (D6). Glossary rule 2 reduces this but does not eliminate it. **The real fix is a data question for CloudNova**: is `account_name` a parent company with `account_id` as a subscription? If so, the grain should change. Documented as a known limitation.

## Pipeline unit checks (pytest)
Date parsing (one case per pattern, plus a `13-01-2024`-style DD-MM case), amount parsing (`"$4,900.00"`, `"1,200.00 EUR"`, `"31432"`, `"$-4,900.00"`), status precedence on a paid/void pair, and the S7 acceptance checks.
