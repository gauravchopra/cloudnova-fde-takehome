# Eval results (last run)

Generated 2026-12-18 18:44 by `python -m evals.run`. LLM: `ollama` / `qwen2.5-coder:7b`. Spec: `specs/04_eval_spec.md`.

## Metric layer (views vs oracle)

| id | question | expected | got | result |
|---|---|---|---|---|
| E1 | What was our total recognized revenue in USD for paid invoices in 2024? | 27823962.36 | 27823962.36 | **PASS** |
| E2 | Which region has the highest average MRR per account? (active accounts) | [['APAC', 6147.3], ['NA', 5632.84], ['EMEA', 5327.66], ['LATAM', 5187.55]] | [['APAC', 6147.297], ['NA', 5632.838], ['EMEA', 5327.6639], ['LATAM', 5187.5462]] | **PASS** |
| E2b | Which region has the highest average MRR per account? (all accounts) | [['APAC', 5987.57], ['EMEA', 5641.12], ['NA', 5482.84], ['LATAM', 5117.22]] | [['APAC', 5987.5744], ['EMEA', 5641.1231], ['NA', 5482.8364], ['LATAM', 5117.2166]] | **PASS** |
| E3 | How much have we given back in refunds? | [292, 8200645.87] | [292, 8200645.87] | **PASS** |
| E4 | What's the churn rate among Enterprise accounts vs Starter? | {'enterprise': 0.2192, 'pro': 0.1977, 'starter': 0.1881} | {'enterprise': 0.2192, 'pro': 0.1977, 'starter': 0.1881} | **PASS** |
| E5 | List the top 5 accounts by revenue, and flag any with CSAT <= 2 | [['ACC-9893', 845500.0, None], ['ACC-3142', 764777.5, True], ['ACC-1214', 759750.0, False], ['ACC-6728', 757400.0, False], ['ACC-5719', 753405.0, False]] | [['ACC-9893', 845500.0, None], ['ACC-3142', 764777.5, True], ['ACC-1214', 759750.0, False], ['ACC-6728', 757400.0, False], ['ACC-5719', 753405.0, False]] | **PASS** |
| E6 | How many invoices are stuck in pending/failed and what's the exposed $? | [498, 396, 26458551.07] | [498, 396, 26458551.07] | **PASS** |

## Agent layer (ask() via ollama/qwen2.5-coder:7b)

| id | question | expected | got | latency ms | result |
|---|---|---|---|---|---|
| E1 | What was our total recognized revenue in USD for paid invoices in 2024? | net 27,823,962.36 | returned paid-only gross | 2,469 | **FAIL** |
| E2 | Which region has the highest average MRR per account? | APAC | first row: ['APAC'] | 2,199 | **PASS** |
| E3 | How much have we given back in refunds? | 8,200,645.87 refunded | refund total matches (abs) | 1,635 | **PASS** |
| E4 | What's the churn rate among Enterprise accounts vs Starter? | {'enterprise': 0.2192, 'starter': 0.1881} | rate matches: {'enterprise': True, 'starter': True} | 1,865 | **PASS** |
| E5 | List the top 5 accounts by revenue, and flag any with CSAT ≤ 2 | ['ACC-9893', 'ACC-3142', 'ACC-1214', 'ACC-6728', 'ACC-5719'] | ids: ['ACC-4999', 'ACC-2365', 'ACC-2660', 'ACC-5719', 'ACC-2258'] | 6,881 | **FAIL** |
| E6 | How many invoices are stuck in pending/failed and what's the exposed $? | 894 / 26,458,551.07 | count=True, exposed $=True | 2,156 | **PASS** |
| E7 | Who are our top 5 customers by revenue? | ['ACC-9893', 'ACC-3142', 'ACC-1214', 'ACC-6728', 'ACC-5719'] | ids: ['ACC-2660', 'ACC-4999', 'ACC-2365', 'ACC-5719', 'ACC-2258'] | 3,151 | **XFAIL** |

latency median 2,199 ms, max 6,881 ms

### E1: FAIL

FAIL: ambiguous wording ('paid invoices' vs recognized revenue); spec decision = net

Answer: Our total recognized revenue in USD for paid invoices in 2024 was $29.6M.

```sql
SELECT SUM(amount_usd) AS total_revenue_usd FROM v_revenue WHERE year = 2024 AND status = 'paid' LIMIT 50
```

### E2: PASS

Answer: The region with the highest average MRR per account is APAC, with an average MRR of $6,147.30.

```sql
SELECT region, AVG(mrr_usd) AS avg_mrr_usd FROM v_account_mrr WHERE is_active GROUP BY region ORDER BY avg_mrr_usd DESC LIMIT 1
```

### E3: PASS

Answer: $8.2M refunded.

```sql
SELECT SUM(amount_usd) AS total_refunds_usd FROM v_refunds LIMIT 50
```

### E4: PASS

Answer: The churn rate for Enterprise accounts is 21.9%, while for Starter accounts it is 18.8%.

```sql
SELECT plan, churn_rate FROM v_churn_by_plan WHERE plan IN ('enterprise', 'starter') LIMIT 50
```

### E5: FAIL

Answer: Gekko Partners, Massive Dynamic Co, Wonka Labs, and Acme Corp are the top 4 accounts by revenue, each with $747,500.00. Nakatomi Inc is the fifth with $635,374.80. Accounts with unknown CSAT scores (Massive Dynamic Co, Wonka Labs, and Nakatomi Inc) are not flagged.

```sql
SELECT v_revenue.account_id, v_revenue.account_name, SUM(v_revenue.amount_usd) AS total_revenue, v_account_mrr.csat_score FROM v_revenue JOIN v_account_mrr ON v_revenue.account_id = v_account_mrr.account_id WHERE v_revenue.year = 2026 GROUP BY v_revenue.account_id, v_revenue.account_name, v_account_mrr.csat_score ORDER BY total_revenue DESC LIMIT 5
```

### E6: PASS

Answer: There are 894 invoices stuck in pending/failed, with an exposed amount of $26,458,551.07.

```sql
SELECT COUNT(*) AS invoices_at_risk, SUM(amount_usd) AS exposed_usd FROM v_receivables_at_risk WHERE status IN ('pending', 'failed') LIMIT 50
```

### E7: XFAIL

XFAIL (expected per SPEC 04): account_ids in a different ranking; see SQL

Answer: The top 5 customers by revenue for the year 2026 are Wonka Labs, Gekko Partners, Massive Dynamic Co, Acme Corp, and Nakatomi Inc, each with a total revenue of $747,500.

```sql
SELECT account_id, account_name, SUM(amount_usd) AS total_revenue FROM v_revenue WHERE year = 2026 GROUP BY account_id, account_name ORDER BY total_revenue DESC LIMIT 5
```
