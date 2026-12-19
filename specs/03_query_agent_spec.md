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
2. The LLM returns JSON `{"in_scope": bool, "sql": "...", "assumptions": "..."}`, enforced with the provider's structured output (Ollama `format`, Anthropic `output_config.format`). The 3 few-shot examples are deliberately not eval questions.
3. Guardrails (G1–G5) run before execution.
4. Execute on a **read-only** DuckDB connection with a timeout.
5. A second, short LLM call phrases the answer from the rows only, giving no numbers that aren't in the rows. Include `assumptions`.

## Guardrails (the production-hardening item)
- G1 Parse with `sqlglot`; exactly one statement, of type SELECT. `WITH … SELECT` (CTEs) and `UNION` count as SELECT.
- G2 Every table referenced must be in the allowlist {v_revenue, v_refunds, v_account_mrr, v_churn_by_plan, v_receivables_at_risk}. CTE names are allowed only if they are plain identifiers (`[A-Za-z_][A-Za-z0-9_]*`) **and do not collide with any real table or view in the database** (raw tables, the views, and DuckDB system views, compared case-insensitively). All other references must be in the allowlist. Table functions (`read_csv(...)`, `duckdb_tables()`), schema-qualified names and `information_schema` are rejected. *Why the collision rule:* inside a CTE's own body (or an earlier CTE), its name still resolves to the real object, so `WITH invoices_clean AS (SELECT * FROM invoices_clean) …` would read the raw table. Found by a background security review after T5; the 4 bypass payloads are regression tests.
- G3 Append `LIMIT 50` if no limit is present; a larger LIMIT is lowered to 50.
- G4 Query timeout of 5 s; read-only connection opened with `enable_external_access=false` and `lock_configuration=true` (defense in depth: no file or network reads even if a guardrail misses something, and SQL cannot turn this back on).
- G5 If the question is out of scope (not about this data) → `status='refused'` and no SQL. A model refusal (`stop_reason == "refusal"`) also → `status='refused'`. No server-side refusal fallback is used (deliberate, to keep the API surface small).
- On a SQL execution error (including a G4 timeout), retry once, feeding the DuckDB error back to the LLM, then return `status='error'`. A G1/G2 violation is **not** retried: `status='error'` with the SQL shown.

## Config (`config.yaml` + `.env`)
`llm.provider` (`ollama` default | `anthropic`), `llm.model`, `llm.base_url`, `llm.timeout_s`, `llm.effort`, `llm.max_tokens`, `query.timeout_s: 5`, `query.max_rows: 50`, `db.path`, `fx`, `fx_mode`, `list_price`. Commit `.env.example`.

### LLM provider (local-first)
- **Default: `ollama`** with `qwen2.5-coder:7b` at `http://localhost:11434`. Rationale: CloudNova's billing data and questions stay on-prem, no paid API key is needed to run or evaluate, and the semantic layer + guardrails (not the model) carry correctness.
- One adapter (`app/llm.py`) gives `ask()` a provider-neutral interface: `complete_json(system, user, schema) -> dict` and `complete_text(system, user) -> str`. Ollama uses its `format` JSON-schema structured output and `temperature: 0`; an unreachable server or invalid JSON → `status='error'`.
- **Optional: `anthropic`** (e.g. `claude-sonnet-5-5`). API key from `.env` only (`ANTHROPIC_API_KEY`), required only when `provider=anthropic`; a missing key → `status='error'` before any request. Structured output via `output_config.format`, `effort: low`, and no `temperature` (Sonnet 5.5 rejects non-default sampling parameters with a 400).
