# Tasks (one commit each; Claude Code implements one task per approval)

- [x] T0 Scaffold: `app/`, `evals/`, `tests/`, `config.yaml`, `.env.example`, `.gitignore` (.env, *.duckdb), `CLAUDE.md`. Commit the specs **before** any code.
- [x] T1 Load + normalize (S1, S3.1–S3.3, S3.6, S3.7, S3.9) with dq_log. Tests.
- [x] T2 Dates + amounts + FX + MRR (S3.4, S3.5, S3.8, S3.10). Tests.
- [x] T3 Dedup (S4) + accounts (S5) + acceptance checks (S7) → DuckDB. `python -m app build` prints the DQ summary.
- [x] T4 Views M1–M5. Metric-layer evals E1–E6 pass against reference_answers.py.
- [x] T5 NL→SQL `ask()` with guardrails G1–G5. CLI `python -m app ask`.
- [x] T6 Agent-layer evals E1–E7, reporting pass/fail and latency.
- [x] T7 README (what/why/run/limitations/next steps), Mermaid diagram in `docs/architecture.md`, export the session log to `docs/`.
  - Next steps must include: expose only the views to the agent through a separate attached DuckDB database, so raw tables are unreachable from the agent's connection (from the T5 security follow-up).
  - Known limitations must include: the local model (qwen2.5-coder:7b) groups by `account_id, account_name` for top-account questions, breaking glossary rule 2 and splitting revenue across an account's names (D6); E5 fails and E7 XFAILs for this reason. Possible fixes: a guardrail rejecting `GROUP BY account_name`, a stronger model, or CloudNova settling the account grain (from the T6 prompt follow-up).
