"""Dedup, accounts, acceptance checks, DuckDB load (specs/01_schema_spec.md S4-S7)."""
import csv
from pathlib import Path

import duckdb
import pandas as pd

from app.clean import DQ_COLUMNS, _log, load_raw, normalize
from app.config import ROOT, load_config
from app.views import create_views

# SPEC S4.2: first wins on conflict
PRECEDENCE = ["refunded", "void", "paid", "failed", "pending"]

# SPEC S2: invoices_clean column -> DuckDB type; the "no" in Nullable means NOT NULL (checked in S7)
INVOICE_TYPES = {
    "invoice_id": "VARCHAR", "account_id": "VARCHAR", "account_name": "VARCHAR", "contact_email": "VARCHAR",
    "email_valid": "BOOLEAN", "region": "VARCHAR", "industry": "VARCHAR", "plan": "VARCHAR",
    "billing_cycle": "VARCHAR", "seats": "INTEGER", "currency": "VARCHAR", "amount_local": "DECIMAL(14,2)",
    "amount_usd": "DECIMAL(14,2)", "discount_pct": "DECIMAL(5,2)", "status": "VARCHAR", "status_raw": "VARCHAR",
    "payment_method": "VARCHAR", "signup_date": "DATE", "invoice_date": "DATE", "churned": "BOOLEAN",
    "csat_score": "SMALLINT", "support_tickets": "INTEGER", "mrr_usd": "DECIMAL(14,2)",
    "is_future_dated": "BOOLEAN", "had_status_conflict": "BOOLEAN",
}
NULLABLE = {"contact_email", "industry", "payment_method", "csat_score"}  # SPEC S2

# SPEC S5
ACCOUNT_ATTRS = ["account_name", "region", "industry", "plan", "seats", "discount_pct", "churned", "csat_score",
                 "mrr_usd"]
ACCOUNT_TYPES = {"account_id": "VARCHAR", **{c: INVOICE_TYPES[c] for c in ACCOUNT_ATTRS},
                 "first_signup_date": "DATE", "invoice_count": "INTEGER", "is_active": "BOOLEAN"}
DQ_TYPES = {"source_row": "INTEGER", "invoice_id": "VARCHAR", "rule_id": "VARCHAR", "raw_value": "VARCHAR",
            "action": "VARCHAR", "note": "VARCHAR"}


class AcceptanceError(Exception):
    """Raised when any SPEC S7 check fails; nothing is written."""


def dedup_near(clean: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """SPEC S4.2-S4.3: one row per invoice_id by status precedence; tie -> first in file."""
    rank = clean["status"].map(PRECEDENCE.index)
    ordered = clean.assign(_rank=rank).sort_values(["invoice_id", "_rank", "source_row"])
    keep = ~ordered.duplicated("invoice_id")
    kept, dropped = ordered[keep], ordered[~keep]

    conflict_ids = clean.groupby("invoice_id")["status"].nunique().loc[lambda n: n > 1].index
    kept = kept.assign(had_status_conflict=kept["invoice_id"].isin(conflict_ids))

    winner = kept.set_index("invoice_id")
    dq: list[dict] = []
    _log(dq, dropped, "NEAR_DUP_DROPPED", dropped["status_raw"], "dropped",
         [f"kept source_row {winner.at[i, 'source_row']} ({winner.at[i, 'status']})" for i in dropped["invoice_id"]])

    kept = kept.drop(columns="_rank").sort_values("source_row").reset_index(drop=True)
    assert kept["invoice_id"].is_unique, "SPEC S4.3: invoice_id not unique after dedup"
    return kept, pd.DataFrame(dq, columns=DQ_COLUMNS)


def build_accounts(inv: pd.DataFrame) -> pd.DataFrame:
    """SPEC S5: attributes from the latest invoice (invoice_date DESC, invoice_id DESC)."""
    latest = (inv.sort_values(["invoice_date", "invoice_id"], ascending=False)
              .drop_duplicates("account_id").set_index("account_id")[ACCOUNT_ATTRS])
    g = inv.groupby("account_id")
    acc = latest.join(g["signup_date"].min().rename("first_signup_date")).join(g.size().rename("invoice_count"))
    acc["is_active"] = ~acc["churned"]
    return acc.reset_index().sort_values("account_id", ignore_index=True)


def count_csv_rows(path) -> int:
    """Independent count of raw data rows for the S7 reconciliation (header excluded)."""
    with open(path, newline="") as f:
        return sum(1 for _ in csv.reader(f)) - 1


def acceptance_checks(raw_rows: int, inv: pd.DataFrame, dq: pd.DataFrame, cfg: dict) -> list[str]:
    """SPEC S7. Returns a list of failed-check messages (empty = all pass)."""
    failures = []
    expected = cfg["data"]["expected_rows"]
    if len(inv) != expected:
        failures.append(f"row count {len(inv)} != expected {expected}")
    if not inv["invoice_id"].is_unique:
        failures.append("invoice_id not unique")
    nulls = {c: int(inv[c].isna().sum()) for c in INVOICE_TYPES if c not in NULLABLE and inv[c].isna().any()}
    if nulls:
        failures.append(f"NULLs in non-nullable columns: {nulls}")
    refunded = inv["status"] == "refunded"
    if not ((inv.loc[refunded, "amount_local"] < 0).all() and (inv.loc[~refunded, "amount_local"] >= 0).all()):
        failures.append("amount sign does not follow status (D5)")
    months = inv["billing_cycle"].map({"annual": 10, "monthly": 1})
    ratio = inv["amount_usd"].abs() / (inv["mrr_usd"] * months)
    share = ((ratio - 1).abs() <= 0.01).mean() if len(inv) else 1.0
    if share < 0.99:
        failures.append(f"FX/list-price reconciliation {share:.2%} < 99% (check fx_mode, D7)")
    dropped = dq.loc[dq["action"] == "dropped", "source_row"].nunique()
    excluded = dq.loc[dq["action"] == "excluded", "source_row"].nunique()
    if raw_rows != len(inv) + dropped + excluded:
        failures.append(f"rows do not reconcile: raw {raw_rows} != clean {len(inv)} + dropped {dropped} "
                        f"+ excluded {excluded}")
    return failures


def _write_table(con, name: str, df: pd.DataFrame, types: dict) -> None:
    cols = ", ".join(f'CAST("{c}" AS {t}) AS "{c}"' for c, t in types.items())
    con.register("_src", df[list(types)])
    con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT {cols} FROM _src")
    con.unregister("_src")


def write_duckdb(inv: pd.DataFrame, acc: pd.DataFrame, dq: pd.DataFrame, path) -> None:
    """Full rebuild of invoices_clean, accounts, dq_log + views M1-M5 in one transaction (SPEC S2, S5, S6, 02)."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(path)) as con:
        con.execute("BEGIN")
        _write_table(con, "invoices_clean", inv, INVOICE_TYPES)
        _write_table(con, "accounts", acc, ACCOUNT_TYPES)
        _write_table(con, "dq_log", dq, DQ_TYPES)
        create_views(con)  # SPEC 02: views rebuilt with the tables, same transaction
        con.execute("COMMIT")


def dq_summary(raw_rows: int, inv: pd.DataFrame, dq: pd.DataFrame) -> str:
    """SPEC S6: counts per rule_id, plus the S7 row reconciliation line."""
    counts = dq.groupby(["action", "rule_id"]).size().reset_index(name="entries")
    lines = ["DQ summary", *(f"  {r.action:<9} {r.rule_id:<28} {r.entries:>6,}" for r in counts.itertuples())]
    dropped = dq.loc[dq["action"] == "dropped", "source_row"].nunique()
    excluded = dq.loc[dq["action"] == "excluded", "source_row"].nunique()
    lines.append(f"Rows: raw {raw_rows:,} = clean {len(inv):,} + dropped {dropped:,} + excluded {excluded:,}")
    return "\n".join(lines)


def build(cfg: dict | None = None) -> str:
    """Raw CSV -> DuckDB. Raises AcceptanceError (and writes nothing) if any S7 check fails."""
    cfg = cfg or load_config()
    raw_path = ROOT / cfg["data"]["raw_path"]
    raw, load_dq = load_raw(raw_path)
    clean, norm_dq = normalize(raw, cfg)
    inv, dedup_dq = dedup_near(clean)
    dq = pd.concat([d for d in (load_dq, norm_dq, dedup_dq) if not d.empty] or [load_dq], ignore_index=True)
    dq = dq.sort_values(["source_row", "rule_id"], ignore_index=True)
    acc = build_accounts(inv)

    raw_rows = count_csv_rows(raw_path)
    summary = dq_summary(raw_rows, inv, dq)
    failures = acceptance_checks(raw_rows, inv, dq, cfg)
    if failures:
        raise AcceptanceError(summary + "\nS7 acceptance checks failed:\n  - " + "\n  - ".join(failures))
    write_duckdb(inv, acc, dq, ROOT / cfg["db"]["path"])
    return summary
