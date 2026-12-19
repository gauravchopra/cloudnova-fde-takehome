# 01 — Cleaned Schema Spec

Source: `data/cloudnova_invoices.csv` (5,125 rows, 19 columns, all read as strings).
Target: DuckDB tables `invoices_clean` (expected **5,000 rows**), `accounts`, `dq_log`.
Every rule below has an ID; code must cite it (`# SPEC S3.2`).

## S1. Load
- S1.1 Read every column as string. Never let the CSV reader infer types.
- S1.2 Trim whitespace on all fields before any mapping (plan has values like `" Starter "`); **then** empty string → NULL (so whitespace-only values become NULL).
- S1.3 Drop exact duplicates on the raw (untrimmed) string values of all 19 columns immediately after load (82 rows; 5,125 → 5,043).

## S2. `invoices_clean` columns
| Column | Type | Rule | Nullable |
|---|---|---|---|
| invoice_id | VARCHAR PK | as-is, pattern `INV-\d+` | no |
| account_id | VARCHAR | as-is, pattern `ACC-\d+` | no |
| account_name | VARCHAR | trimmed | no |
| contact_email | VARCHAR | S3.6 | yes |
| email_valid | BOOLEAN | S3.6 | no |
| region | VARCHAR | ∈ {NA, EMEA, APAC, LATAM} | no |
| industry | VARCHAR | as-is; blank → NULL (422 rows) | yes |
| plan | VARCHAR | S3.1 ∈ {starter, pro, enterprise} | no |
| billing_cycle | VARCHAR | S3.2 ∈ {monthly, annual} | no |
| seats | INTEGER | > 0 | no |
| currency | VARCHAR | ∈ {USD, EUR, GBP} | no |
| amount_local | DECIMAL(14,2) | S3.4 | no |
| amount_usd | DECIMAL(14,2) | S3.5 | no |
| discount_pct | DECIMAL(5,2) | 0 ≤ x < 100 | no |
| status | VARCHAR | S3.3 ∈ {paid, pending, failed, refunded, void} | no |
| status_raw | VARCHAR | original value, kept for audit | no |
| payment_method | VARCHAR | S3.7 | yes |
| signup_date | DATE | S3.8 | no |
| invoice_date | DATE | S3.8 | no |
| churned | BOOLEAN | S3.9 | no |
| csat_score | SMALLINT | 1–5; blank → NULL (623 rows) | yes |
| support_tickets | INTEGER | ≥ 0 | no |
| mrr_usd | DECIMAL(14,2) | S3.10 | no |
| is_future_dated | BOOLEAN | invoice_date > `config.run_date` (pinned, 2026-12-18, for reproducible evals) | no |
| had_status_conflict | BOOLEAN | S4.2 | no |

## S3. Normalization rules (match case-insensitively after trimming)
- **S3.1 plan:** starter ← {starter, start, tier 1}; pro ← {pro, professional, tier 2}; enterprise ← {enterprise, ent, tier 3}.
- **S3.2 billing_cycle:** monthly ← {monthly}; annual ← {annual, annually, yearly}.
- **S3.3 status:** paid ← {paid, complete, completed, success}; pending ← {pending, in_review, awaiting}; failed ← {failed, declined, error}; refunded ← {refunded, refund, charged_back}; void ← {void, cancelled, canceled}.
- **Unmapped values in S3.1–S3.3 and S3.9 → row goes to `dq_log` as `UNMAPPED_<COL>` and is excluded.** Never guess a mapping.
- **S3.4 amount_local:** strip `$ € £`, thousands commas and the currency suffix (`USD|EUR|GBP`); parse as decimal; take the absolute value; **negate it if status = refunded** (D5). If a symbol or suffix currency ≠ `currency`, log `CURRENCY_MISMATCH` and exclude the row (0 rows today, but the check is required). An amount that is not a number after stripping → `BAD_AMOUNT`, excluded. Arithmetic uses exact decimals, rounded half-up to the cent. Values with no cents (e.g. `31432`) are accepted as-is.
- **S3.5 amount_usd:** `round(amount_local / fx[currency], 2)`, with fx from `config.yaml`: `{USD: 1.00, EUR: 1.08, GBP: 1.27}`. Direction is assumption D7 (divide: it reconciles to list price). Expose it as config `fx_mode: divide|multiply`, default `divide`.
- **S3.6 contact_email:** replace `_at_` with `@`; lowercase. `email_valid` = matches `^[^@\s]+@[^@\s]+\.[^@\s]+$`. Blank → NULL with `email_valid = false`.
- **S3.7 payment_method:** credit_card ← {credit card, credit_card}; ach ← {ach}; wire ← {wire, wire transfer}; invoice ← {invoice}; blank → NULL.
- **S3.8 dates:** try these patterns in order; any other shape → `dq_log BAD_DATE`, row excluded.
  | Pattern | Format |
  |---|---|
  | `\d{4}-\d{2}-\d{2}` | %Y-%m-%d |
  | `\d{4}/\d{2}/\d{2}` | %Y/%m/%d |
  | `\d{2}/\d{2}/\d{4}` | %m/%d/%Y (D2) |
  | `\d{2}-\d{2}-\d{4}` | %d-%m-%Y (D1) |
  | `[A-Z][a-z]{2} \d{1,2} \d{4}` | %b %d %Y |
- **S3.9 churned:** true ← {true, yes, 1, y}; false ← {false, no, 0, n}.
- **S3.10 mrr_usd:** `list_price[plan] × seats × (1 − discount_pct/100)`, list_price from config `{starter: 49, pro: 99, enterprise: 299}`. Independent of billing cycle and currency. List price is already USD.

## S4. Deduplication (runs after S3)
- S4.1 Exact duplicates: see S1.3 (removed at load).
- S4.2 For each `invoice_id` that is still duplicated, keep the row whose normalized status ranks first in **[refunded, void, paid, failed, pending]**; on a tie (same normalized status, 27 ids, only `status_raw` differs) keep the row that comes first in the file (lowest `source_row`). Groups of 3+ rows follow the same rule. Set `had_status_conflict = true` on the kept row if the group had more than one distinct normalized status (16 ids). Log every dropped row to `dq_log` as `NEAR_DUP_DROPPED`.
- S4.3 After S4, `invoice_id` must be unique. Assert this.

## S5. `accounts` table (one row per account_id)
- Attributes `account_name, region, industry, plan, seats, discount_pct, churned, csat_score, mrr_usd` come from the account's **latest invoice** (order by invoice_date DESC, invoice_id DESC; invoice_id compares as text; 0 accounts have two invoices on one date today). A NULL csat_score on the latest invoice stays NULL.
- `first_signup_date` = min(signup_date); `invoice_count`; `is_active` = NOT churned.

## S6. `dq_log`
Columns: `source_row, invoice_id, rule_id, raw_value, action ('fixed'|'excluded'|'dropped'), note`. `source_row` is the 1-based data row in the raw CSV (header not counted); it identifies a row even when `invoice_id` repeats. A row with several problems gets one entry per problem.

| rule_id | action | Source |
|---|---|---|
| `UNMAPPED_PLAN`, `UNMAPPED_BILLING_CYCLE`, `UNMAPPED_STATUS`, `UNMAPPED_CHURNED` | excluded | S3.1–S3.3, S3.9 |
| `UNMAPPED_PAYMENT_METHOD` | fixed (set to NULL, row kept) | S3.7 |
| `EMAIL_AT_FIXED` | fixed | S3.6 (invalid emails are not logged; `email_valid` captures them) |
| `OUT_OF_RANGE_SEATS` (integer > 0), `OUT_OF_RANGE_DISCOUNT_PCT` (0 ≤ x < 100), `OUT_OF_RANGE_CSAT_SCORE` (integer 1–5, NULL allowed), `OUT_OF_RANGE_SUPPORT_TICKETS` (integer ≥ 0) | excluded | S2 types/ranges; a non-numeric or (non-nullable) NULL value also counts as out of range |
| `CURRENCY_MISMATCH` | excluded | S3.4 (symbol/suffix currency ≠ `currency`) |
| `BAD_AMOUNT` | excluded | S3.4 (not a number after stripping, or blank) |
| `BAD_DATE` | excluded | S3.8 (`note` names the column: signup_date or invoice_date) |
| `EXACT_DUP_DROPPED` | dropped | S1.3 (`note` names the kept `source_row`) |
| `NEAR_DUP_DROPPED` | dropped | S4.2 (`raw_value` = dropped `status_raw`; `note` names the kept row) |

No log rows for trimming (S1.2).
The pipeline prints a summary of counts per rule_id at the end of every run.

## S7. Acceptance checks (pipeline fails if any is false)
- Row count of `invoices_clean` = `config.data.expected_rows` (5,000 on the provided file).
- `invoice_id` unique; no NULLs in non-nullable columns.
- Every refunded row has amount_local < 0; every other row has amount_local ≥ 0.
- Reconciliation: for ≥ 99% of rows, `|amount_usd| / (mrr_usd × (10 if annual else 1))` is within 1 ± 0.01. This also catches an inverted FX setting.
- Row reconciliation: raw CSV rows = `invoices_clean` rows + distinct `source_row` with action `dropped` + distinct `source_row` with action `excluded` (5,125 = 5,000 + 125 + 0).
- On any failure the build stops with every failing check listed and writes nothing, so the previous database is left intact. Each successful build fully replaces the three tables.
