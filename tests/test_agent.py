import json

import duckdb
import pytest

from app.agent import (REFUSAL_TEXT, SQL_SCHEMA, GuardrailError, ask, build_prompt, catalog_names, guard_sql,
                       run_sql)
from app.llm import LLMError, LLMRefusal
from app.build import build
from app.config import load_config


# ---------- G1-G3 (pure, no DB) ----------

# what catalog_names() returns for raw tables + views (system views omitted here; covered by the DB tests)
CATALOG = frozenset({"invoices_clean", "accounts", "dq_log", "v_revenue", "v_refunds", "v_account_mrr",
                     "v_churn_by_plan", "v_receivables_at_risk"})

@pytest.mark.parametrize("sql,expected", [
    ("select * from v_revenue", "SELECT * FROM v_revenue LIMIT 50"),  # G3 append
    ("select * from v_revenue limit 10", "SELECT * FROM v_revenue LIMIT 10"),  # small limit kept
    ("select * from v_revenue limit 500", "SELECT * FROM v_revenue LIMIT 50"),  # T5: cap at 50
    ("with t as (select region, amount_usd from v_revenue) select region, sum(amount_usd) from t group by 1",
     "WITH t AS (SELECT region, amount_usd FROM v_revenue) SELECT region, SUM(amount_usd) FROM t GROUP BY 1 LIMIT 50"),
    ("select 1 from v_revenue union all select 2 from v_refunds",
     "SELECT 1 FROM v_revenue UNION ALL SELECT 2 FROM v_refunds LIMIT 50"),
])
def test_guard_allows(sql, expected):  # SPEC G1, G2, G3
    assert guard_sql(sql, CATALOG) == expected


@pytest.mark.parametrize("sql,rule", [
    ("select 1 from v_revenue; select 2 from v_refunds", "G1"),
    ("drop table invoices_clean", "G1"),
    ("delete from v_revenue", "G1"),
    ("insert into v_revenue values (1)", "G1"),
    ("select * from", "G1"),  # does not parse
    ("select * from invoices_clean", "G2"),  # raw table
    ("select * from accounts", "G2"),
    ("select * from dq_log", "G2"),
    ("select * from main.v_revenue", "G2"),  # schema-qualified
    ("select * from information_schema.tables", "G2"),
    ("select * from read_csv('data/cloudnova_invoices.csv')", "G2"),  # table function
    ("select * from duckdb_tables()", "G2"),
    ("select * from v_revenue where account_id in (select account_id from accounts)", "G2"),  # subquery
])
def test_guard_rejects(sql, rule):  # SPEC G1, G2
    with pytest.raises(GuardrailError, match=rule):
        guard_sql(sql, CATALOG)


# ---------- G4 + agent flow (built DB, fake LLM) ----------

@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "agent.duckdb"
    cfg = {**load_config(), "db": {"path": str(path)}}
    build(cfg)
    return cfg


# Regression: G2 bypasses found by the background security review (T5 follow-up). Each one read
# raw data before the fix: a CTE named after a real object resolves to that object inside its own body.
BYPASS_PAYLOADS = {
    "self-ref CTE shadows raw table":
        "WITH invoices_clean AS (SELECT * FROM invoices_clean) SELECT count(*) AS n FROM invoices_clean",
    "self-ref CTE on dq_log": "WITH dq_log AS (SELECT * FROM dq_log) SELECT count(*) AS n FROM dq_log",
    "forward ref to later CTE":
        "WITH a AS (SELECT * FROM accounts), accounts AS (SELECT 1 AS x) SELECT count(*) AS n FROM a",
    "quoted file path as CTE": 'WITH "data/cloudnova_invoices.csv" AS (SELECT * FROM "data/cloudnova_invoices.csv") '
                               'SELECT count(*) AS n FROM "data/cloudnova_invoices.csv"',
}


@pytest.mark.parametrize("name", BYPASS_PAYLOADS)
def test_cte_shadowing_bypasses_rejected(cfg, name):  # SPEC G2
    with pytest.raises(GuardrailError, match="G2: CTE name"):
        guard_sql(BYPASS_PAYLOADS[name], catalog_names(cfg["db"]["path"]))


def test_catalog_includes_raw_tables_views_and_system_views(cfg):  # SPEC G2
    catalog = catalog_names(cfg["db"]["path"])
    assert {"invoices_clean", "accounts", "dq_log", "v_revenue", "duckdb_tables", "sqlite_master"} <= catalog


def test_cte_with_safe_name_still_allowed(cfg):  # SPEC G2: legitimate CTEs keep working
    sql = guard_sql("WITH t AS (SELECT region, amount_usd FROM v_revenue) SELECT count(*) AS n FROM t",
                    catalog_names(cfg["db"]["path"]))
    assert run_sql(sql, cfg["db"]["path"], 5)[0]["n"] > 0


@pytest.mark.parametrize("sql", ["SELECT count(*) FROM 'data/cloudnova_invoices.csv'",
                                 "SELECT count(*) FROM read_csv('data/cloudnova_invoices.csv')"])
def test_connection_blocks_file_reads(cfg, sql):  # SPEC G4 defense in depth: even if a guard missed it
    with pytest.raises(duckdb.Error, match="Permission Error"):
        run_sql(sql, cfg["db"]["path"], 5)


def test_connection_config_cannot_be_unlocked(cfg):  # SPEC G4: lock_configuration
    with pytest.raises(duckdb.Error, match="Cannot change configuration"):
        run_sql("SET enable_external_access = true", cfg["db"]["path"], 5)


def test_run_sql_is_read_only(cfg):  # SPEC G4
    with pytest.raises(duckdb.Error):
        run_sql("CREATE TABLE x (a INT)", cfg["db"]["path"], 5)


def test_run_sql_times_out(cfg):  # SPEC G4
    slow = "SELECT sum(a.range * b.range) FROM range(100000000) a, range(100000) b"
    with pytest.raises(duckdb.Error, match="timed out"):
        run_sql(slow, cfg["db"]["path"], 0.2)


def test_prompt_exposes_only_views(cfg):  # SPEC 03 Flow 1: raw tables are not exposed
    prompt = build_prompt(cfg["db"]["path"], cfg)
    for view in ["v_revenue", "v_refunds", "v_account_mrr", "v_churn_by_plan", "v_receivables_at_risk"]:
        assert f"### {view}" in prompt
    for raw in ["invoices_clean", "dq_log", "FROM accounts"]:  # amount_local appears only in glossary rule 3
        assert raw not in prompt
    assert "account_name as a label only" in prompt  # glossary rule 2
    assert "Otherwise query all time" in prompt and "never add a year filter" in prompt  # E5 prompt fix


class FakeClient:
    """Scripted stand-in implementing the app/llm.py adapter: queued replies, recorded requests."""

    def __init__(self, *replies):
        self.queue, self.calls = list(replies), []

    def _next(self, kind, system, user):
        self.calls.append({"kind": kind, "system": system, "user": user})
        reply = self.queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def complete_json(self, system, user, schema):
        assert schema is SQL_SCHEMA
        return self._next("json", system, user)

    def complete_text(self, system, user):
        return self._next("text", system, user)


def sql_reply(sql, in_scope=True, assumptions=""):
    return {"in_scope": in_scope, "sql": sql, "assumptions": assumptions}


def test_ask_happy_path(cfg):  # SPEC 03 Flow 1-5
    client = FakeClient(sql_reply("select count(*) as n from v_refunds", assumptions="all time"),
                        "There were 292 refunds.")
    a = ask("How many refunds?", cfg, client)
    assert (a.status, a.sql, a.rows, a.answer) == (
        "ok", "SELECT COUNT(*) AS n FROM v_refunds LIMIT 50", [{"n": 292}], "There were 292 refunds.")
    first, second = client.calls
    assert first["kind"] == "json" and "### v_revenue" in first["system"]  # view schemas in the prompt
    assert json.loads(second["user"])["rows"] == [{"n": 292}]  # phrased from rows only
    assert json.loads(second["user"])["assumptions"] == "all time"
    assert a.latency_ms >= 0


def test_ask_out_of_scope_refused(cfg):  # SPEC G5
    client = FakeClient(sql_reply("", in_scope=False))
    a = ask("What's the weather in Paris?", cfg, client)
    assert (a.status, a.sql, a.rows, a.answer) == ("refused", None, [], REFUSAL_TEXT)
    assert len(client.calls) == 1  # no phrasing call


def test_ask_model_refusal(cfg):  # T5: provider refusal -> refused, no fallback
    a = ask("anything", cfg, FakeClient(LLMRefusal("declined")))
    assert a.status == "refused" and a.sql is None


def test_ask_retries_once_on_execution_error(cfg):  # SPEC 03 retry
    client = FakeClient(sql_reply("select no_such_col from v_revenue"),
                        sql_reply("select count(*) as n from v_revenue"),
                        "ok")
    a = ask("q", cfg, client)
    assert a.status == "ok" and a.sql == "SELECT COUNT(*) AS n FROM v_revenue LIMIT 50"
    feedback = client.calls[1]["user"]
    assert "no_such_col" in feedback and "DuckDB error" in feedback


def test_ask_errors_after_second_failure(cfg):  # SPEC 03 retry, then status='error'
    client = FakeClient(sql_reply("select bad1 from v_revenue"), sql_reply("select bad2 from v_revenue"))
    a = ask("q", cfg, client)
    assert a.status == "error" and "bad2" in a.sql and "bad2" in a.error
    assert len(client.calls) == 2  # exactly one retry, no phrasing call


def test_ask_guardrail_violation_not_retried(cfg):  # T5 decision
    client = FakeClient(sql_reply("select * from invoices_clean"))
    a = ask("q", cfg, client)
    assert a.status == "error" and "G2" in a.error and len(client.calls) == 1


def test_ask_llm_unreachable_is_a_clean_error(cfg):  # provider down -> status='error', no SQL
    a = ask("q", cfg, FakeClient(LLMError("ollama not reachable")))
    assert a.status == "error" and "not reachable" in a.error and a.sql is None


def test_ask_malformed_llm_reply_is_an_error(cfg):
    a = ask("q", cfg, FakeClient({"sql": "select 1"}))  # missing in_scope/assumptions
    assert a.status == "error" and "missing" in a.error
