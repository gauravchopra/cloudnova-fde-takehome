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
