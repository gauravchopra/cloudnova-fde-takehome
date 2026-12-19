# Project: CloudNova NL revenue Q&A (Track B)
Specs in /specs are the source of truth. Read specs/00_overview.md first.

## Rules
- Implement ONE task from specs/tasks.md at a time. Plan first, wait for approval, then code.
- Never invent business logic. If a spec is silent or ambiguous, STOP and ask.
- Cite spec IDs in comments for every rule (e.g. `# SPEC S3.4`).
- Minimal code; reuse existing functions; no duplicate helpers.
- Config (FX, list prices, paths, model) lives in config.yaml; secrets only in .env.
- Never import pipeline code into evals/reference_answers.py, and never copy expected values from pipeline output.
- After each task: run `pytest -q` and report the results; suggest a commit message.

## Stack
Python 3.11, pandas, DuckDB, sqlglot, anthropic SDK, pytest.
Commands: `python -m app build` | `python -m app ask "<q>"` | `python -m evals.run`