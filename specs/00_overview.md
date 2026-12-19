# 00 — Overview, Scope & Decision Log

## Problem
CloudNova finance wants to ask revenue and customer questions in plain English **and trust the answers**.
Trust comes from (1) a documented, deterministic cleaning + metric layer and (2) every answer showing the SQL that produced it.

## Track
**Track B: spec-driven pipeline + NL→SQL agent.** The stakeholder questions are aggregations (sum, rate, rank), where pure RAG retrieves rows but can't aggregate reliably.

## Architecture (target)
```
raw CSV ─► clean (pandas, per 01_schema_spec) ─► DuckDB: invoices_clean, accounts, dq_log
                                                     │
                                                     ▼
                                     semantic views (per 02_metrics_spec)
                                                     │
NL question ─► LLM (sees ONLY view schemas + metric glossary) ─► SQL ─► guardrails ─► DuckDB ─► answer + SQL
```
**Principle: the LLM picks a metric; it never defines one.** Business rules live in SQL views that are tested, not in prompts.

## In scope (60 min)
Cleaning pipeline, DQ report, 5 semantic views, `python -m app ask "..."` CLI, eval harness (7 cases), SQL guardrails as the hardening item.

## Out of scope
UI, multi-turn chat, live FX, incremental loads, RAG over free text, auth.

## Decision log (D = decided, Q = open question for CloudNova)
| # | Topic | Decision | Evidence / impact |
|---|---|---|---|
| D1 | Ambiguous `DD-DD-YYYY` dates | Parse as **DD-MM-YYYY** | In 151/239 invoice dates (162/293 signup) the 1st part > 12; the 2nd part is never > 12. Not actually ambiguous in this file. |
| D2 | `NN/NN/YYYY` dates | Parse as **MM/DD/YYYY** | The 2nd part > 12 in 786/1320 rows; the 1st part never > 12. |
| D3 | Exact duplicate rows | Drop | 82 rows. |
| D4 | Near-duplicates (same `invoice_id`) | Keep one row by status precedence **refunded > void > paid > failed > pending** | 43 ids; only `status` differs. 27 agree once normalized; 16 genuinely conflict (7 paid/pending, 5 paid/void, 2 paid/failed, 2 paid/refunded). Reversals win (conservative revenue); otherwise the later lifecycle state wins. |
| D5 | Amount sign | **Sign comes from status**: refunded → negative, everything else → positive | 2 rows were "paid" with negative amounts; both are near-duplicates of refunds and D4 resolves them. |
| D6 | Account grain | **`account_id`** is the customer key | 3,815 ids vs 200 names; 976 ids carry more than one name. Attributes (plan/region/churned) also vary within an id. Account attributes = **latest invoice** (by `invoice_date`, tie → `invoice_id`). |
| D7 | **FX direction (assumption)** | **Assume `usd = local / rate`** | The doc says "EUR→USD 1.08", which implies multiplying. But the stored amounts reconcile to USD list price only if divided: `amount_EUR / (list × seats × (1−disc) × months) = 1.080` across all 1,080 EUR rows (GBP: 1.270 across 486 rows). So the data was generated as `local = usd × rate`, and dividing recovers the true USD. **Impact if wrong: 2024 revenue is $27.82M (÷) vs $30.76M (×), an 11% swing.** Mitigations: (a) `fx_mode` in config can flip it, (b) the S7 reconciliation check fails loudly if the direction is wrong, (c) flagged in the README limitations for CloudNova to confirm. |
| Q2 | "Average MRR per account" | Active (non-churned) accounts only; also report all-accounts | APAC ranks first under both, so the answer is robust. |
| Q3 | Future-dated invoices | Keep; flag `is_future_dated` | 79 future-dated (62 in 2027, 17 in late Dec 2026, vs run_date 2026-12-18). |
| Q4 | `failed` invoices later retried | Count as exposed $ | No link between retries exists in the data. |
