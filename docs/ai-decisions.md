# AI decisions log

## T0
T0: Claude flagged 4 spec gaps (model, run_date, deps, db.path). Resolved:
1. `llm.model: claude-sonnet-5-5` (config-driven, can switch to opus).
2. `run_date: 2026-12-18` added to config; `is_future_dated = invoice_date > config.run_date` (pinned for reproducible evals).
3. `requirements.txt` added with major versions pinned; `db.path: data/cloudnova.duckdb`.
Spec S2 amended for run_date.
