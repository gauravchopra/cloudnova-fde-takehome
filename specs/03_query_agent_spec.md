# 03 — NL Query Agent Spec (API contract)

## Interface
CLI: `python -m app ask "<question>"`. Also `python -m app build`, which runs the pipeline and creates the views.
Python: `ask(question: str) -> Answer`

```python
@dataclass
class Answer:
    question: str
    sql: str | None          # always shown to the user
    rows: list[dict]         # max 50
    answer: str              # 1–3 sentences, numbers formatted as USD
    status: Literal['ok', 'refused', 'error']
    error: str | None
    latency_ms: int
```

## Flow
1. Build the prompt: system rules + the schemas of the M1–M5 views (columns and types) + the glossary from 02 + 3 few-shot Q→SQL examples. **Raw tables are not exposed.**
2. The LLM returns JSON `{"sql": "...", "assumptions": "..."}`.
3. Guardrails (G1–G5) run before execution.
4. Execute on a **read-only** DuckDB connection with a timeout.
5. A second, short LLM call phrases the answer from the rows only, giving no numbers that aren't in the rows. Include `assumptions`.

## Guardrails (the production-hardening item)
- G1 Parse with `sqlglot`; exactly one statement, of type SELECT.
- G2 Every table referenced must be in the allowlist {v_revenue, v_refunds, v_account_mrr, v_churn_by_plan, v_receivables_at_risk}.
- G3 Append `LIMIT 50` if no limit is present.
- G4 Query timeout of 5 s; read-only connection.
- G5 If the question is out of scope (not about this data) → `status='refused'` and no SQL.
- On a SQL execution error, retry once, feeding the DuckDB error back to the LLM, then return `status='error'`.

## Config (`config.yaml` + `.env`)
`llm.model`, `llm.temperature: 0`, `db.path`, `fx`, `fx_mode`, `list_price`. API key from `.env` only (`ANTHROPIC_API_KEY`). Commit `.env.example`.
