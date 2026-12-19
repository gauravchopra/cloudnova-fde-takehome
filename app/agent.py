"""NL -> SQL agent over the semantic views (specs/03_query_agent_spec.md)."""
import datetime as dt
import json
import re
import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

import duckdb
import sqlglot
from sqlglot import exp

from app.config import ROOT, load_config
from app.llm import LLMError, LLMRefusal, make_client
from app.views import GLOSSARY, VIEWS

ALLOWED_VIEWS = {name for name, _, _ in VIEWS}  # SPEC G2
PLAIN_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")  # SPEC G2: CTE names must be plain identifiers
# SPEC G4 hardening (defense in depth): no file/network access, settings cannot be changed back by SQL
LOCKED_CONFIG = {"enable_external_access": False, "lock_configuration": True}
VALUE_HINT_COLS = {  # small-cardinality columns whose values the LLM may filter on
    "v_revenue": ["region", "plan", "billing_cycle", "currency", "status"],
    "v_account_mrr": ["region", "plan"],
    "v_receivables_at_risk": ["status"],
}

# SPEC 03 Flow 1: 3 few-shot examples; deliberately NOT the eval questions (E1-E7)
FEW_SHOTS = [
    ("What was net revenue by region in 2025?",
     "SELECT region, sum(amount_usd) AS net_revenue_usd FROM v_revenue WHERE year = 2025 "
     "GROUP BY region ORDER BY net_revenue_usd DESC"),
    ("How many refunds did each plan have, and how much was refunded?",
     "SELECT plan, count(*) AS refunds, sum(amount_usd) AS refunded_usd FROM v_refunds "
     "GROUP BY plan ORDER BY refunded_usd"),
    ("What is the average MRR of active Enterprise accounts?",
     "SELECT avg(mrr_usd) AS avg_mrr_usd, count(*) AS accounts FROM v_account_mrr "
     "WHERE is_active AND plan = 'enterprise'"),
]

# SPEC 03 Flow 2 + G5 (T5 decision: in_scope added, enforced by structured output)
SQL_SCHEMA = {
    "type": "object",
    "properties": {
        "in_scope": {"type": "boolean"},
        "sql": {"type": "string"},
        "assumptions": {"type": "string"},
    },
    "required": ["in_scope", "sql", "assumptions"],
    "additionalProperties": False,
}

REFUSAL_TEXT = "I can only answer questions about CloudNova's invoices, revenue, refunds, MRR, churn and receivables."


@dataclass
class Answer:  # SPEC 03 Interface
    question: str
    sql: str | None
    rows: list[dict] = field(default_factory=list)
    answer: str = ""
    status: Literal["ok", "refused", "error"] = "ok"
    error: str | None = None
    latency_ms: int = 0


class GuardrailError(Exception):
    """Generated SQL violates G1/G2. Not retried (T5 decision)."""


# ---------- guardrails ----------

def _connect(db_path):
    """Read-only, locked-down connection used for everything the agent runs (SPEC G4)."""
    return duckdb.connect(str(db_path), read_only=True, config=LOCKED_CONFIG)


def catalog_names(db_path) -> frozenset[str]:
    """Every table and view name in the database (incl. system views), lower-cased, for the G2 CTE check."""
    with _connect(db_path) as con:
        rows = con.execute("SELECT table_name FROM duckdb_tables() "
                           "UNION SELECT view_name FROM duckdb_views()").fetchall()
    return frozenset(r[0].lower() for r in rows)


def guard_sql(sql: str, catalog: frozenset[str], max_rows: int = 50) -> str:
    """SPEC G1-G3. Returns the SQL to execute (with LIMIT applied) or raises GuardrailError.

    catalog = every real table/view name (catalog_names). A CTE may not reuse one: inside a CTE body
    its own name still resolves to the real object, which would bypass the allowlist.
    """
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise GuardrailError(f"G1: SQL does not parse: {e}") from None
    if len(statements) != 1:
        raise GuardrailError(f"G1: expected exactly one statement, got {len(statements)}")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.SetOperation)):  # SELECT, incl. WITH ... SELECT and UNION
        raise GuardrailError(f"G1: only SELECT is allowed, got {type(tree).__name__.upper()}")

    cte_names = set()
    for cte in tree.find_all(exp.CTE):  # SPEC G2: CTE names must be safe before they are exempted
        name = cte.alias
        if not PLAIN_IDENTIFIER.fullmatch(name or ""):
            raise GuardrailError(f"G2: CTE name {name!r} is not a plain identifier")
        if name.lower() in catalog:
            raise GuardrailError(f"G2: CTE name '{name}' collides with a database table/view")
        cte_names.add(name.lower())
    for table in tree.find_all(exp.Table):  # SPEC G2
        if not isinstance(table.this, exp.Identifier):
            raise GuardrailError(f"G2: table functions are not allowed ({table.sql('duckdb')})")
        if table.db or table.catalog:
            raise GuardrailError(f"G2: schema-qualified names are not allowed ({table.sql('duckdb')})")
        if table.name.lower() not in ALLOWED_VIEWS | cte_names:
            raise GuardrailError(f"G2: '{table.name}' is not one of {sorted(ALLOWED_VIEWS)}")

    limit = tree.args.get("limit")  # SPEC G3 (+ T5 decision: cap a larger LIMIT at max_rows)
    value = limit.expression if limit is not None else None
    if limit is None or not (isinstance(value, exp.Literal) and value.is_int and int(value.name) <= max_rows):
        tree = tree.limit(max_rows)
    return tree.sql("duckdb")


def run_sql(sql: str, db_path, timeout_s: float) -> list[dict]:
    """SPEC G4: read-only connection; interrupt the query after timeout_s."""
    with _connect(db_path) as con:
        timer = threading.Timer(timeout_s, con.interrupt)
        timer.start()
        try:
            cur = con.execute(sql)
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, map(_jsonable, row))) for row in cur.fetchall()]
        except duckdb.InterruptException:
            raise duckdb.Error(f"query timed out after {timeout_s:g}s") from None
        finally:
            timer.cancel()


def _jsonable(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


# ---------- prompt ----------

def build_prompt(db_path, cfg: dict) -> str:
    """SPEC 03 Flow 1: rules + view schemas (from DuckDB) + glossary + few-shots. No raw tables."""
    parts = []
    with _connect(db_path) as con:
        for name, description, _ in VIEWS:
            cols = con.execute(f"DESCRIBE {name}").fetchall()
            lines = [f"### {name}\n{description}", "Columns: " + ", ".join(f"{c[0]} {c[1]}" for c in cols)]
            for col in VALUE_HINT_COLS.get(name, []):
                values = [r[0] for r in con.execute(f"SELECT DISTINCT {col} FROM {name} ORDER BY 1").fetchall()]
                lines.append(f"{col} values: {', '.join(map(str, values))}")
            parts.append("\n".join(lines))
    glossary = "\n".join(f"{i}. {rule}" for i, rule in enumerate(GLOSSARY, 1))
    shots = "\n\n".join(f"Q: {q}\nSQL: {s}" for q, s in FEW_SHOTS)
    return f"""You translate questions about CloudNova's billing data into one DuckDB SELECT query.

Rules:
- Query ONLY these views: {", ".join(sorted(ALLOWED_VIEWS))}. No other tables exist for you.
- Write exactly one read-only SELECT (CTEs allowed). Pick a metric from a view; never redefine one.
- Only filter by date when the question names a time period (a year, quarter, month, or a relative
  period such as "this year" or "last quarter"). Otherwise query all time; never add a year filter on your own.
- For relative periods only: today is {cfg["run_date"]} ("this year" = {cfg["run_date"].year}).
- If the question is not about this data (invoices, revenue, refunds, MRR, accounts, churn, receivables),
  set in_scope to false and sql to "".
- Put any interpretation you made (time window, active vs all accounts, sign of refunds) in assumptions.

## Views
{chr(10).join(parts)}

## Glossary (always follow)
{glossary}

## Examples
{shots}"""


# ---------- LLM calls (via the provider adapter in app/llm.py) ----------

PHRASE_SYSTEM = (
    "Answer the user's question in 1-3 sentences using ONLY the query result rows given. "
    "Do not state any number that is not in the rows (you may round and format it). "
    "Format money as USD (e.g. $8.2M or $1,234.56). Refunds are stored as negative amounts: "
    "describe them as money refunded (e.g. \"$8.2M refunded\"). NULL CSAT means unknown. "
    "If assumptions are given, mention them briefly. If there are no rows, say no data matched.")


def _generate_sql(client, system: str, question: str, feedback: str | None = None) -> dict:
    """SPEC 03 Flow 2: structured JSON {in_scope, sql, assumptions}. feedback = prior SQL + DuckDB error."""
    user = question if feedback is None else f"{question}\n\nYour previous SQL failed. Fix it.\n{feedback}"
    out = client.complete_json(system, user, SQL_SCHEMA)
    missing = set(SQL_SCHEMA["required"]) - set(out)
    if missing:
        raise LLMError(f"LLM reply is missing {sorted(missing)}")
    return out


def _phrase(client, question: str, sql: str, rows: list[dict], assumptions: str) -> str:
    """SPEC 03 Flow 5: answer from the rows only; include assumptions."""
    user = json.dumps({"question": question, "sql": sql, "rows": rows, "assumptions": assumptions}, default=str)
    return client.complete_text(PHRASE_SYSTEM, user)


# ---------- entry point ----------

def ask(question: str, cfg: dict | None = None, client=None) -> Answer:
    """SPEC 03 Flow 1-5 with guardrails G1-G5 and one retry on a SQL execution error."""
    cfg = cfg or load_config()
    start = time.perf_counter()
    result = Answer(question=question, sql=None)
    db_path = ROOT / cfg["db"]["path"]
    try:
        client = client or make_client(cfg)
        system = build_prompt(db_path, cfg)
        catalog = catalog_names(db_path)
        out = _generate_sql(client, system, question)
        if not out["in_scope"]:  # SPEC G5
            result.status, result.answer = "refused", REFUSAL_TEXT
        else:
            for attempt in range(2):  # SPEC 03: retry once on execution error
                result.sql = guard_sql(out["sql"], catalog, cfg["query"]["max_rows"])
                try:
                    result.rows = run_sql(result.sql, db_path, cfg["query"]["timeout_s"])
                    break
                except duckdb.Error as e:
                    if attempt == 1:
                        raise
                    out = _generate_sql(client, system, question,
                                        feedback=f"SQL:\n{result.sql}\nDuckDB error: {e}")
                    if not out["in_scope"]:
                        raise GuardrailError("model declared the question out of scope on retry") from None
            result.answer = _phrase(client, question, result.sql, result.rows, out["assumptions"])
    except LLMRefusal as e:
        result.status, result.answer, result.error = "refused", REFUSAL_TEXT, str(e)
    except (LLMError, GuardrailError, duckdb.Error) as e:
        result.status, result.error = "error", f"{type(e).__name__}: {e}"
        result.answer = "I couldn't answer that reliably; see the error and SQL below."
    result.latency_ms = int((time.perf_counter() - start) * 1000)
    return result
