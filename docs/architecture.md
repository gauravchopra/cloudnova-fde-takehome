# Architecture

Raw CSV → deterministic cleaning (pandas, per `specs/01_schema_spec.md`) → DuckDB tables → **semantic views** that hold every business rule (`specs/02_metrics_spec.md`) → an NL→SQL agent that may query **only those views**, behind guardrails (`specs/03_query_agent_spec.md`) → an answer plus the SQL that produced it. An independent oracle grades both layers (`specs/04_eval_spec.md`).

**Principle:** the LLM picks a metric; it never defines one.

```mermaid
flowchart LR
    subgraph BUILD["python -m app build  (app/clean.py, app/build.py)"]
        direction TB
        CSV[("data/cloudnova_invoices.csv<br/>5,125 raw rows")]
        L["load_raw<br/>S1: strings only, trim, NULLs,<br/>drop 82 exact dups"]
        N["normalize<br/>S3: plan/status/cycle maps, emails,<br/>amounts, FX to USD (D7), dates, MRR"]
        D["dedup_near<br/>S4: status precedence, 43 near dups"]
        A["build_accounts<br/>S5: latest invoice per account_id"]
        C{"acceptance_checks<br/>S7: 5,000 rows, unique ids,<br/>sign, FX reconciliation,<br/>raw = clean + dropped + excluded"}
        CSV --> L --> N --> D --> A --> C
        L & N & D -.->|dq_log rows| C
    end

    subgraph DB["DuckDB  data/cloudnova.duckdb"]
        direction TB
        T[("tables<br/>invoices_clean · accounts · dq_log")]
        V[["views M1-M5 (app/views.py)<br/>v_revenue · v_refunds · v_account_mrr<br/>v_churn_by_plan · v_receivables_at_risk"]]
        T --> V
    end

    C -- "all pass: write tables + views<br/>in one transaction" --> T
    C -- "any fail: stop, write nothing" --> X(["AcceptanceError"])

    subgraph ASK["python -m app ask / demo  (app/agent.py, app/llm.py)"]
        direction TB
        Q[/"question"/]
        P["build_prompt<br/>view schemas + values, glossary,<br/>3 few-shots (no raw tables)"]
        LLM1["LLM call 1: complete_json<br/>{in_scope, sql, assumptions}"]
        G5{"G5 in scope?"}
        G["guard_sql<br/>G1 one SELECT · G2 views only,<br/>safe CTE names · G3 LIMIT 50"]
        R["run_sql<br/>G4 read-only, no file access,<br/>locked config, 5 s timeout"]
        RT{"execution error?<br/>retry once with<br/>the DuckDB error"}
        LLM2["LLM call 2: complete_text<br/>phrase from rows only"]
        ANS[/"Answer<br/>answer · sql · rows · status · latency_ms"/]
        Q --> P --> LLM1 --> G5
        G5 -- no --> REF(["status = refused, no SQL"])
        G5 -- yes --> G --> R --> RT
        RT -- "ok" --> LLM2 --> ANS
        RT -- "failed twice" --> ERR(["status = error, SQL shown"])
        G -- "violation (not retried)" --> ERR
    end

    subgraph PROVIDER["LLM provider (config.yaml llm.provider)"]
        OL["ollama (default, local)<br/>qwen2.5-coder:7b, format = JSON schema"]
        AN["anthropic (optional)<br/>key from .env only"]
    end

    V --> P
    V --> R
    LLM1 <--> PROVIDER
    LLM2 <--> PROVIDER

    subgraph EVALS["python -m evals.run  (evals/)"]
        direction TB
        O["reference_answers.py<br/>independent pandas oracle<br/>(imports no pipeline code)"]
        M["metric layer<br/>hand-written SQL on views"]
        AG["agent layer<br/>E1-E7 through ask(), rows graded,<br/>PASS/FAIL/XFAIL + latency"]
        OUT[("docs/eval_results.md")]
        O --> M & AG --> OUT
    end

    CSV --> O
    V --> M
    ANS --> AG
```

## Where each box lives

| Box | Code | Spec |
|---|---|---|
| load_raw, normalize | `app/clean.py` | S1, S3 |
| dedup_near, build_accounts, acceptance_checks, write to DuckDB | `app/build.py` | S4–S7 |
| views M1–M5 + glossary | `app/views.py` | 02 |
| build_prompt, guard_sql, run_sql, ask, Answer | `app/agent.py` | 03 Flow, G1–G5 |
| LLM provider adapter (Ollama / Anthropic) | `app/llm.py` | 03 Config |
| CLI: `demo`, `build`, `ask` | `app/__main__.py` | 03 Interface |
| oracle | `evals/reference_answers.py` | 04 |
| metric + agent eval runner | `evals/run.py` | 04 |
| all tunables (paths, FX, list prices, run date, model, timeouts) | `config.yaml` | 03 Config |
