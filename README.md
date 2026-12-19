# CloudNova: Ask Your Revenue Data in Plain English

Finance asks a question in plain English and gets an answer **plus the SQL that produced it**. The numbers can be trusted because every business rule (what counts as revenue, how refunds net out, what MRR means, which duplicate wins) lives in **tested SQL views**, not in the AI. The AI only picks which view to query, behind guardrails, and it runs **locally**, so the data never leaves the machine and no API key is needed.

Track B (spec-driven pipeline + NL→SQL agent). The brief is in [docs/ASSIGNMENT.md](docs/ASSIGNMENT.md); the customer briefing is in [data/BUSINESS_CONTEXT.md](data/BUSINESS_CONTEXT.md).

```text
$ python -m app ask "How much have we given back in refunds?"
$8.2M refunded.

SQL:
SELECT SUM(amount_usd) AS total_refunds_usd FROM v_refunds LIMIT 50

status=ok latency=1666 ms
```

## How to run

Prerequisites: Python 3.11 and [Ollama](https://ollama.com) (the default, local LLM).

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
ollama pull qwen2.5-coder:7b          # ~4.7 GB, one time; `ollama serve` must be running

python -m app demo                    # single demo command: build + 3 stakeholder questions
```

Other commands:

| Command | What it does |
|---|---|
| `python -m app build` | Clean the CSV, run the acceptance checks, write DuckDB (`data/cloudnova.duckdb`), print the data-quality summary |
| `python -m app ask "<question>"` | Answer one question: answer, SQL, rows, status, latency |
| `python -m evals.run [--layer metric\|agent\|all]` | Run the eval harness; writes [docs/eval_results.md](docs/eval_results.md) |
| `pytest -q` | 152 offline tests (no LLM needed) |

**No API key is needed.** To use Claude instead of the local model, set `llm.provider: anthropic` and `llm.model: claude-sonnet-5-5` in `config.yaml`, and put `ANTHROPIC_API_KEY` in `.env` (see `.env.example`; `.env` is gitignored). Every other setting (paths, FX rates, list prices, run date, timeouts) is in [`config.yaml`](config.yaml).

## What happens to the data

```text
python -m app build
Rows: raw 5,125 = clean 5,000 + dropped 125 + excluded 0
  dropped   EXACT_DUP_DROPPED    82   identical rows
  dropped   NEAR_DUP_DROPPED     43   same invoice_id, different status → refunded > void > paid > failed > pending
  fixed     EMAIL_AT_FIXED      140   "billing_at_x.com" → "billing@x.com"
```

Every row is accounted for in `dq_log`, and the build refuses to write anything if an acceptance check fails. The checks are: row count, unique IDs, refund sign, FX reconciliation against list price, and the row reconciliation above. Architecture diagram: **[docs/architecture.md](docs/architecture.md)**.

## The spec (written first, drives the build)

| Spec | Covers |
|---|---|
| [specs/00_overview.md](specs/00_overview.md) | Scope, architecture and the **decision log** (D1–D7 decided, Q2–Q4 open questions for CloudNova) |
| [specs/01_schema_spec.md](specs/01_schema_spec.md) | Cleaned schema, normalization rules S1–S3, dedup S4, accounts S5, DQ log S6, acceptance checks S7 |
| [specs/02_metrics_spec.md](specs/02_metrics_spec.md) | Semantic views M1–M5 + the glossary given to the LLM |
| [specs/03_query_agent_spec.md](specs/03_query_agent_spec.md) | `ask()` contract, guardrails G1–G5, LLM provider config |
| [specs/04_eval_spec.md](specs/04_eval_spec.md) | Eval cases E1–E7, tolerances, grading, the expected failure |
| [specs/tasks.md](specs/tasks.md) | The 8 tasks (T0–T7), one commit each |

Code cites rule IDs (`# SPEC S3.4`). Where the spec was silent, the build stopped and asked; each answer was written back into the spec and logged in [docs/ai-decisions.md](docs/ai-decisions.md).

## Key design decisions and trade-offs

- **Semantic views over free-form SQL on raw tables.** The LLM sees only the 5 views, their columns and a 4-rule glossary. Business logic is tested SQL, so a weak model can choose the wrong metric but can't invent one.
- **FX direction is an assumption (D7).** The briefing says "EUR→USD 1.08", which implies multiplying. But the stored amounts only reconcile to list price if **divided**, across all 1,080 EUR and 486 GBP rows. **Impact: 2024 revenue is $27.82M (divide) vs $30.76M (multiply), an 11% swing.** It's one config switch (`fx_mode`), and the S7 reconciliation check fails loudly if it's set wrong. CloudNova needs to confirm this.
- **Customer = `account_id` (D6).** 200 company names are spread across 3,815 account IDs, and attributes vary within an ID. Account attributes come from each account's latest invoice.
- **Near-duplicates: reversals win (D4).** When two rows share an `invoice_id`, refunded/void beats paid, which errs toward conservative revenue.
- **Revenue is recognized on the invoice date (cash basis).** Annual invoices count in full when issued; spreading them over 12 months is out of scope.
- **Local-first LLM.** Ollama with `qwen2.5-coder:7b` by default: data stays on-prem, there's no per-query cost and no key to manage. Claude is one config line away through the same two-method adapter (`app/llm.py`).
- **Production hardening: SQL guardrails + latency measurement.**
  - Each query is parsed (one SELECT only), allowlisted (views only, and CTE names can't shadow real tables), capped at `LIMIT 50` and given a 5 s timeout.
  - The connection is read-only with file access disabled, and that setting can't be changed from SQL.
  - Out-of-scope questions are refused.
  - A background security review found a CTE-shadowing bypass in the first version. It's fixed, and the payloads are now regression tests.

## Evaluation

`python -m evals.run` checks each question at two layers against an **independent pandas oracle** (`evals/reference_answers.py`, written from the spec and importing no pipeline code). Money must match within ±$1 and rates within ±0.0005; rankings must match exactly. Full results with the generated SQL: [docs/eval_results.md](docs/eval_results.md).

| Case | Stakeholder question | Expected | Metric layer (views) | Agent layer (local 7B) |
|---|---|---|---|---|
| E1 | Total recognized revenue for paid invoices in 2024 | $27,823,962.36 net | PASS | **FAIL**: ambiguous wording ("paid invoices"); returned paid-only gross $29.6M |
| E2 | Region with the highest average MRR per account | APAC ($6,147.30) | PASS | PASS |
| E3 | How much given back in refunds | $8,200,645.87 (292 invoices) | PASS | PASS |
| E4 | Churn rate, Enterprise vs Starter | 21.92% vs 18.81% | PASS | PASS |
| E5 | Top 5 accounts by revenue, flag CSAT ≤ 2 | ACC-9893 (CSAT unknown), ACC-3142 (flag), … | PASS | **FAIL**: grouped by account name (see limitations) |
| E6 | Invoices stuck in pending/failed, exposed $ | 894, $26,458,551.07 | PASS | PASS |
| E7 | Top 5 *customers* by revenue | same as E5 | — | **XFAIL** (expected): "customers" is ambiguous (D6) |

**The business logic is right in every case (metric layer 7/7).** The agent gets 4 of 6 right on the local model. Its two failures are a genuinely ambiguous question and a known small-model mistake, and both show up with their SQL rather than as a confident wrong answer. Agent latency: median ~2.2 s, max ~6.3 s per question on a laptop.

## Known limitations and failure modes

- **The local model groups top-account questions by `account_id, account_name`** (E5, E7). This breaks glossary rule 2: an account's name varies across its invoices, so its revenue gets split and the top 5 comes out wrong. Possible fixes: a guardrail rejecting `GROUP BY account_name`, a stronger model, or CloudNova settling the account grain (below).
- **"Customer" is ambiguous (E7).** If `account_name` is the parent company and `account_id` a subscription, the grain should change. That's a business question, not a code fix.
- **Ambiguous wording (E1).** "Revenue for paid invoices" can mean net (paid minus refunds, the spec's choice) or paid-only gross. The agent states its assumptions, but a 7B model sometimes picks the other reading.
- **The FX direction is assumed (D7)** until CloudNova confirms it; see above.
- **Rankings with ties can vary between runs** on the local model, even at temperature 0.
- **Future-dated invoices** (79, after the pinned run date of 2026-12-18) are kept and flagged (`is_future_dated`), not excluded.
- **Failed invoices that were later retried** can't be linked (no retry ID in the data), so "exposed $" may double-count (Q4).
- **The guardrails are parser-based.** The raw tables live in the same database file as the views; isolation is enforced by the SQL checks plus the locked connection, not by the storage layout.
- Single-turn only, with no auth, UI or conversation memory. The eval set is small (7 cases, one run each).

## Next steps (with another day)

1. **Expose only the views to the agent through a separate attached DuckDB database**, so raw tables can't be reached from the agent's connection at all.
2. Add a guardrail that rejects `GROUP BY account_name`, letting the existing retry correct E5.
3. Take the open questions to CloudNova: FX direction (D7), account grain (D6), average MRR over active vs all accounts (Q2), failed-invoice retries (Q4).
4. Add CI: a GitHub Action running `pytest` and the metric-layer evals on every push.
5. Run the agent evals several times per case and report pass rates; compare `qwen2.5-coder:7b` with Claude through the provider switch.
6. Add ratable revenue recognition for annual plans as a second revenue view.

## How AI was used

This was built with Claude Code, driven from the specs one task at a time:

- **[CLAUDE.md](CLAUDE.md)**: the working rules. Specs are the source of truth; implement one task at a time, plan first and wait for approval; never invent business logic, stop and ask instead; cite spec IDs; keep config in `config.yaml` and secrets in `.env`; the oracle must never import pipeline code.
- **[.claude/commands/next-task.md](.claude/commands/next-task.md)**: `/next-task T<n>` makes Claude list the rule IDs and ambiguities, propose files, and **wait for approval** before writing code.
- **[.claude/settings.json](.claude/settings.json)**: allows test, build and eval commands; denies reading `.env`.
- **[docs/ai-decisions.md](docs/ai-decisions.md)**: every gap Claude flagged, what was decided, and where the AI was overridden. Examples: the local model replaced Claude when no paid key was available; a simpler G2 rule was chosen over scope tracking; a beta fallback feature was deliberately left out; E1 was kept failing rather than tuning the prompt to the eval.
- **[docs/session-log.md](docs/session-log.md)**: trimmed session transcript.

## Build time

Specs were drafted beforehand with Claude (chat) after profiling all 5,125 rows.
Active build: ~45 min (6:08–6:52) across 8 spec-driven tasks (T0–T7) in one Claude Code
session, with every plan reviewed before code. Overrides and spec amendments are in
[docs/ai-decisions.md](docs/ai-decisions.md).

## Repo layout

| Path | Contents |
|---|---|
| `app/` | `clean.py` (S1–S3), `build.py` (S4–S7), `views.py` (M1–M5), `agent.py` (`ask()`, G1–G5), `llm.py` (provider adapter), `__main__.py` (CLI) |
| `evals/` | `reference_answers.py` (independent oracle), `run.py` (metric + agent eval runner) |
| `tests/` | 152 offline pytest tests: rules, dedup, acceptance checks, views, guardrails, adapters, eval grading |
| `specs/` | The specs above |
| `docs/` | Architecture, eval results, AI decision log, session log, assignment |
| `data/` | Raw CSV and business context (the built DuckDB file is gitignored) |
| `config.yaml` | All tunables; `.env.example` lists the one optional secret |
