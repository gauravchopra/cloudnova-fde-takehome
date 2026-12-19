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

## T5
T5: Claude flagged 7 gaps plus credentials. Resolved, with spec 03 amended:
1. **No `temperature`.** `claude-sonnet-5-5` rejects non-default sampling parameters (400). Answers stay steady through a fixed prompt, structured output and `llm.effort: low`. The config test was updated.
2. **`in_scope` added** to the SQL JSON (`{in_scope, sql, assumptions}`), enforced by structured output (`output_config.format` JSON schema). G5 uses it.
3. **`llm.effort: low`** for both calls, for latency (T6 reports it).
4. **Deliberate omission: no server-side refusal fallback** (beta `server-side-fallback-2026-07-01`). The Claude API reference recommends it by default for Sonnet 5.5; the user chose a smaller API surface. A model refusal maps to `status='refused'`.
5. G1 allows CTEs and UNION; G2 rejects table functions, schema-qualified names and `information_schema`; CTE names don't count as tables.
6. A G1/G2 violation is not retried: `status='error'` with the SQL shown. Only execution errors (including a timeout) get the single retry.
7. G3 lowers an existing LIMIT above 50 to 50.
Credentials: an `ANTHROPIC_API_KEY` in `.env`, as the spec says (user creates it); no CLI sign-in. A missing key gives `status='error'` with a clear message, before any request.
Defaults: the few-shot examples are not eval questions; view schemas and small-cardinality column values are read from DuckDB at runtime; rows are JSON-friendly (Decimal → float, date → ISO); the CLI exits 1 only on `error`.

### T5 change of plan: local-first LLM provider
The user has no paid API key, so the LLM provider is now config-driven, with spec 03 amended:
- `llm.provider: ollama` is the default (`qwen2.5-coder:7b` at `http://localhost:11434`). Rationale: data stays on-prem, no key is needed, and correctness lives in the views and guardrails, not the model.
- `anthropic` stays as an optional path; the key from `.env` is required only when `provider=anthropic`.
- One adapter, `app/llm.py`, with `complete_json(system, user, schema)` and `complete_text(system, user)`. Ollama uses its `format` JSON-schema structured output and `temperature: 0` (fine locally; only Sonnet 5.5 rejects temperature). It calls Ollama's HTTP API through the standard library, so there's no new dependency.
- `ask()`'s flow, the guardrails and the agent tests are unchanged; the fake client now implements the adapter. A new `tests/test_llm.py` covers both adapters without network or API.
- Live check (local Ollama): refunds → "$8.2M refunded" ✓; out-of-scope weather question → refused ✓; E1 wording ("for paid invoices") → the model added `status='paid'` and returned paid-only gross $29.6M instead of net $27.8M. Left for T6 (agent-layer evals); the prompt was not tuned in T5.

### T5 security follow-up (found by background security review)
An automated background security review flagged the G2 table allowlist after T5. Claude confirmed with read-only queries that **4 payloads got around it** and read raw data: a CTE named after a raw table that refers to itself (`invoices_clean`, `dq_log`), a forward reference to a later CTE named `accounts`, and a quoted CSV file path used as a CTE name. Cause: G2 let CTE names through everywhere, but inside a CTE's own body (or an earlier CTE) the name still refers to the real object.
Fix, chosen by the user (a simpler rule than full scope tracking):
1. **G2**: a CTE name must be a plain identifier and must not collide with any real table or view, including DuckDB system views (case-insensitive, from `catalog_names()`). Every other reference must be one of the 5 views.
2. **G4 defense in depth**: the agent's connection is read-only with `enable_external_access=false` and `lock_configuration=true`. File reads now fail with a permission error even if the parser misses something, and `SET` can't undo it.
Regression tests: the 4 payloads, file reads through `'x.csv'` and `read_csv`, the setting being locked, and a check that ordinary CTEs still work. After the fix, the original exploit script is blocked on all 5 payloads.
Deferred to T7 next steps: put the views in a separate attached DuckDB database so raw tables can't be reached from the agent's connection at all.

## T6
T6: Claude raised 8 points; all approved as suggested, with spec 04 amended:
1. The agent layer grades `ask()`'s **result rows** with one check per case, whatever the column names. The answer text is rounded, so it can't meet ±$1.
2. **E1** keeps its question as written and expects **net**. The live run returns paid-only gross ($29.6M) and is reported as "FAIL: ambiguous wording ('paid invoices' vs recognized revenue); spec decision = net". No prompt tuning.
3. E7: XFAIL is expected and doesn't affect the exit code; XPASS is reported but not a failure. Failure notes say why each case actually failed.
4. One untimed warm-up call, then median and max latency.
5. `--layer metric|agent|all`; if Ollama is down, agent cases become FAILs rather than a crash.
6. One run per case (`temperature: 0`).
7. Every run writes `docs/eval_results.md` for reviewers.
8. pytest stays offline: the grading checks and runner are tested with canned rows and `Answer`s.
Live result (ollama / qwen2.5-coder:7b): metric 7/7; agent: E2, E3, E4, E6 PASS; **E1 FAIL** (as above); **E5 FAIL**; E7 XFAIL; median latency ~2.2 s, max ~6.7 s.
**Finding (open):** E5 and E7 fail because the model adds `WHERE year = 2026` although neither question names a year. The likely trigger is the T5 prompt line "Today is 2026-12-18. 'This year' means 2026." It's a general prompt bias, not ambiguous wording. E7 didn't fail for its documented reason (grouping by account_name); it grouped by account_id but with the wrong time filter. The prompt is unchanged pending the user's decision.

### T6 follow-up: E5 prompt fix (separate change, user-approved)
- **Change:** the T5 prompt line "Today is 2026-12-18. 'This year' means 2026." becomes: filter by date only when the question names a time period; otherwise query all time and never add a year filter unasked; today's date is for relative periods only. This is a general rule, not aimed at one eval question.
- **Before:** E5 and E7 SQL had `WHERE year = 2026` → wrong top 5.
- **After:** the year filter is gone from both (confirmed in the generated SQL). Agent results are unchanged at 4/7: E1 FAIL (ambiguous wording, as agreed), **E5 still FAIL**, E7 XFAIL. Median latency ~2.2 s.
- **Second cause found (open):** the model now writes `GROUP BY account_id, account_name`. Names vary within an account_id (D6), so each account's revenue is split across its names, and the top 5 becomes a tie at $747,500 instead of ACC-9893 at $845,500. This breaks glossary rule 2 ("never group by account_name") and is E7's documented risk. No further prompt change pending the user's decision.
- **Decision (user):** commit the prompt fix as is. The account_name grouping is recorded as a **T7 known limitation** (task line updated), with no guardrail for now.

## T7
T7: Claude raised 5 points. Resolved:
1. **Session log**: the user runs `/export` themselves; Claude trims it into `docs/session-log.md` (user's messages verbatim, short per-task summaries, overrides; email and secrets redacted; system messages left out).
2. **Single demo command**: added `python -m app demo` (build + 3 stakeholder questions, reusing `build()` and `ask()`).
3. One copy of the diagram, in `docs/architecture.md`, linked from the README (avoids two drifting copies).
4. `.env.example` now says the key is needed only for `provider=anthropic`.
5. Timebox line: the user supplied the exact wording; added to the README as "## Build time" (commit times 18:07–18:46 agree).
The README includes both items required by tasks.md: next step "views in a separate attached DB" and limitation "local model groups by account_name (E5 fail, E7 XFAIL)".
Session log: the user ran `/export` to `docs/raw-session.txt`. Claude read it, checked it for emails, keys and local paths (none in content; the CLI header showing the account plan and one scratchpad path were dropped), wrote `docs/session-log.md` with every user message word for word plus short summaries and overrides (★), and deleted the raw file before any commit.
