"""Semantic views + metric glossary (specs/02_metrics_spec.md). The only objects the NL->SQL agent may query."""

# M1 columns; reused by M2 and M5 (T4 decision: spec says `SELECT ...`)
INVOICE_COLS = ("invoice_id, account_id, account_name, region, plan, billing_cycle, currency, "
                "invoice_date, year(invoice_date) AS year, amount_usd, status")

# (name, description passed to the LLM verbatim, sql)
VIEWS = [
    ("v_revenue",  # SPEC M1: annual invoices recognized in full on invoice_date
     "Invoices that count toward revenue: paid (positive) and refunded (negative, nets out). "
     "Sum amount_usd for net recognized revenue.",
     f"SELECT {INVOICE_COLS} FROM invoices_clean WHERE status IN ('paid','refunded')"),
    ("v_refunds",  # SPEC M2: amount_usd stays negative (D5)
     "Refunded/charged-back invoices. amount_usd is negative.",
     f"SELECT {INVOICE_COLS} FROM invoices_clean WHERE status = 'refunded'"),
    ("v_account_mrr",  # SPEC M3
     "One row per account with current MRR (USD) from its latest invoice. Churned accounts have "
     "is_active = false. For 'average MRR per account', default to active accounts.",
     "SELECT account_id, account_name, region, plan, mrr_usd, is_active, churned, csat_score FROM accounts"),
    ("v_churn_by_plan",  # SPEC M4
     "Churn rate = churned accounts / all accounts, by the account's current plan.",
     "SELECT plan, count(*) AS accounts, sum(churned::INT) AS churned_accounts, "
     "avg(churned::INT) AS churn_rate FROM accounts GROUP BY plan"),
    ("v_receivables_at_risk",  # SPEC M5
     "Invoices stuck in pending or failed; amount_usd is the exposed amount.",
     f"SELECT {INVOICE_COLS} FROM invoices_clean WHERE status IN ('pending','failed')"),
]

# SPEC 02 "Glossary rules passed to the LLM"
GLOSSARY = [
    "\"Revenue\" means SUM(amount_usd) from v_revenue unless the user explicitly says gross or paid-only.",
    "\"Customer\" or \"account\" means account_id. Show account_name as a label only and never group by it.",
    "Money is always USD. Never sum amount_local.",
    "NULL CSAT means \"unknown\", not \"fine\". Flags on CSAT must show unknown separately.",
]


def create_views(con) -> None:
    for name, _, sql in VIEWS:
        con.execute(f"CREATE OR REPLACE VIEW {name} AS {sql}")
