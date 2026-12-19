# AI decisions log

## T0
T0: Claude flagged 4 spec gaps (model, run_date, deps, db.path). Resolved:
1. `llm.model: claude-sonnet-5-5` (config-driven, can switch to opus).
2. `run_date: 2026-12-18` added to config; `is_future_dated = invoice_date > config.run_date` (pinned for reproducible evals).
3. `requirements.txt` added with major versions pinned; `db.path: data/cloudnova.duckdb`.
Spec S2 amended for run_date.

## T1
T1: Claude flagged 5 gaps (dedup needs raw values, logging of fixes, unmapped payment_method, trim/NULL order, numeric casts with no owning task). Resolved, with spec 01 amended:
1. **New S1.3**: exact duplicates dropped on raw (untrimmed) string values right after load (82 rows, 5,125 → 5,043). S4.1 now points to S1.3. Dedup before or after trimming gives the same 82.
2. `EMAIL_AT_FIXED` logged (action `fixed`). Invalid emails are not logged; `email_valid` captures them. Trimming is not logged.
3. Unmapped payment_method → NULL + `UNMAPPED_PAYMENT_METHOD` (`fixed`), row kept.
4. **S1.1/S1.2 reworded**: trim first, then empty string → NULL.
5. Numerics are cast and range-checked in T1 → `OUT_OF_RANGE_<COL>` (`excluded`). A non-numeric value, or a NULL in a non-nullable column, also counts as out of range.
6. **S6 amended** with a table of all rule_ids and their actions. `CURRENCY_MISMATCH`'s action is left to T2, because S3.4 says "log" but not whether to exclude.

## T2
T2: Claude flagged 4 gaps. Resolved, with spec 01 S3.4 and S6 amended:
1. `CURRENCY_MISMATCH` → row excluded.
2. New `BAD_AMOUNT` (excluded) for an amount that is not a number after stripping, or is blank.
3. `is_future_dated` is computed in T2, where dates are parsed.
4. `BAD_DATE` logs the failing column in `note`; it stays one rule ID.
Rounding: exact decimals, half-up to the cent. This was checked against float rounding: identical on all 5,043 rows, so no decision was needed.
Observation (not yet resolved): the S2 rule flags 79 rows as future-dated: 62 dated 2027 plus 17 dated 2026-12-19..31. Overview Q3 says "62 invoices dated 2027", which counts only the 2027 ones.

## T3
T3 folds in two follow-ups from T2: overview Q3 is reworded to "79 future-dated (62 in 2027, 17 in late Dec 2026, vs run_date 2026-12-18)", and the 82 exact duplicates are logged as `EXACT_DUP_DROPPED` with a new S7 row reconciliation (raw = clean + dropped + excluded).
Claude flagged 3 gaps with real rows; all resolved as suggested, with spec 01 S4.2, S6 and S7 amended:
1. Same-status near-dup ties (27 ids, only `status_raw` differs) → keep the first row in the file.
2. `dq_log` gains `source_row` (1-based CSV data row), so the reconciliation counts rows, not log entries, even when `invoice_id` repeats.
3. `data.expected_rows: 5000` in config replaces the hard-coded S7 count.
Zero-row defaults, applied per the user's instruction and logged here:
- One log entry per problem on a row; reconciliation counts distinct `source_row`.
- Near-dup groups of 3+ rows use the same rule.
- An S7 failure raises with every failing check listed, before anything is written to DuckDB.
- Each build is a full rebuild (`CREATE OR REPLACE`).
- `accounts.csat_score` stays NULL if the latest invoice has none.
- The S5 tie-break compares `invoice_id` as text (as SQL VARCHAR would); 0 accounts have two invoices on one date.
Result: raw 5,125 = clean 5,000 + dropped 125 (82 exact + 43 near) + excluded 0; 16 status conflicts; 3,815 accounts.

## T4
T4: Claude flagged 7 gaps; all resolved as suggested, with specs 02 and 04 amended:
1. M2 `v_refunds` and M5 `v_receivables_at_risk` reuse M1's columns (the spec said `SELECT ...`).
2. `evals/reference_answers.py` gains `answers(path) -> dict`; `main()` prints it. The logic is unchanged and it still imports no pipeline code.
3. E3 compares absolute values; the view stays negative (D5). For T5, answers should phrase it as "$8.2M refunded".
4. E2 is checked twice: active accounts (E2) and all accounts (E2b); APAC is first in both.
5. E5's CSAT flag is true, false or unknown (glossary rule 4); the ranking by account_id must match exactly.
6. `python -m evals.run` reads the built DB and stops if it is missing; no silent rebuild.
7. One pytest checks that the oracle reproduces the 04 spec table, so spec, oracle and pipeline can't drift apart.
Result: metric layer 7/7 PASS (E1, E2, E2b, E3, E4, E5, E6).
