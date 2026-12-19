# 02 — Metrics Spec (semantic layer)

All business logic lives in these DuckDB views (defined in `app/views.py`, created by `python -m app build` in the same transaction as the tables). The NL→SQL agent may query **only** these views. Each view has a one-line description that is passed to the LLM as the metric glossary.

## M1. `v_revenue` — recognized revenue lines
> "Invoices that count toward revenue: paid (positive) and refunded (negative, nets out). Sum amount_usd for net recognized revenue."
```sql
SELECT invoice_id, account_id, account_name, region, plan, billing_cycle, currency,
       invoice_date, year(invoice_date) AS year, amount_usd, status
FROM invoices_clean WHERE status IN ('paid','refunded')
```
- Annual invoices are recognized **in full on invoice_date** (cash-basis, per the business context). Spreading them over 12 months (ratable recognition) is out of scope; noted in the README.

## M2. `v_refunds`
> "Refunded/charged-back invoices. amount_usd is negative."
`SELECT <M1 columns> FROM invoices_clean WHERE status = 'refunded'`. amount_usd stays negative (D5); answers phrase it as money given back, e.g. "$8.2M refunded".

## M3. `v_account_mrr` — current MRR per account
> "One row per account with current MRR (USD) from its latest invoice. Churned accounts have is_active = false. For 'average MRR per account', default to active accounts."
`SELECT account_id, account_name, region, plan, mrr_usd, is_active, churned, csat_score FROM accounts`
- Annual invoices map to the same MRR (no ÷10 or ÷12; MRR comes from list price, not the invoice amount).

## M4. `v_churn_by_plan`
> "Churn rate = churned accounts / all accounts, by the account's current plan."
```sql
SELECT plan, count(*) AS accounts, sum(churned::INT) AS churned_accounts,
       avg(churned::INT) AS churn_rate
FROM accounts GROUP BY plan
```

## M5. `v_receivables_at_risk`
> "Invoices stuck in pending or failed; amount_usd is the exposed amount."
`SELECT <M1 columns> FROM invoices_clean WHERE status IN ('pending','failed')`. `status` lets answers split pending vs failed.

## Glossary rules passed to the LLM
1. "Revenue" means `SUM(amount_usd)` from `v_revenue` unless the user explicitly says gross or paid-only.
2. "Customer" or "account" means `account_id`. Show `account_name` as a label only and never group by it.
3. Money is always USD. Never sum `amount_local`.
4. NULL CSAT means "unknown", not "fine". Flags on CSAT must show unknown separately.
