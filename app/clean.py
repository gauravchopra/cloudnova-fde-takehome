"""Load + normalize raw invoices (specs/01_schema_spec.md S1, S3, S6)."""
import re

import pandas as pd

# SPEC S6: dq_log columns
DQ_COLUMNS = ["invoice_id", "rule_id", "raw_value", "action", "note"]

# SPEC S3.1
PLAN = {**dict.fromkeys(["starter", "start", "tier 1"], "starter"),
        **dict.fromkeys(["pro", "professional", "tier 2"], "pro"),
        **dict.fromkeys(["enterprise", "ent", "tier 3"], "enterprise")}
# SPEC S3.2
CYCLE = {"monthly": "monthly", **dict.fromkeys(["annual", "annually", "yearly"], "annual")}
# SPEC S3.3
STATUS = {**dict.fromkeys(["paid", "complete", "completed", "success"], "paid"),
          **dict.fromkeys(["pending", "in_review", "awaiting"], "pending"),
          **dict.fromkeys(["failed", "declined", "error"], "failed"),
          **dict.fromkeys(["refunded", "refund", "charged_back"], "refunded"),
          **dict.fromkeys(["void", "cancelled", "canceled"], "void")}
# SPEC S3.7
PAYMENT = {**dict.fromkeys(["credit card", "credit_card"], "credit_card"), "ach": "ach",
           **dict.fromkeys(["wire", "wire transfer"], "wire"), "invoice": "invoice"}
# SPEC S3.9
CHURNED = {**dict.fromkeys(["true", "yes", "1", "y"], True),
           **dict.fromkeys(["false", "no", "0", "n"], False)}

# SPEC S3.6
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# SPEC S6 / S2: numeric columns -> (integer only?, nullable?, range check)
NUMERIC = {
    "seats": (True, False, lambda x: x > 0),
    "discount_pct": (False, False, lambda x: (x >= 0) & (x < 100)),
    "csat_score": (True, True, lambda x: (x >= 1) & (x <= 5)),
    "support_tickets": (True, False, lambda x: x >= 0),
}


def load_raw(path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str, keep_default_na=False)  # SPEC S1.1: all strings, no inference
    df = df.drop_duplicates(ignore_index=True)  # SPEC S1.3: exact dups on raw (untrimmed) values
    df = df.apply(lambda s: s.str.strip())  # SPEC S1.2: trim first
    return df.replace("", None)  # SPEC S1.2: then empty -> NULL


def _log(dq, ids, rule_id, raw, action, note=""):
    dq.extend({"invoice_id": i, "rule_id": rule_id, "raw_value": r, "action": action, "note": note}
              for i, r in zip(ids, raw))


def _map(df, col, mapping, dq, exclude=True):
    """Case-insensitive map (SPEC S3). Unmapped -> dq_log; returns (mapped, bad_mask)."""
    raw = df[col]
    mapped = raw.str.lower().map(mapping)
    bad = mapped.isna() if exclude else (mapped.isna() & raw.notna())
    _log(dq, df.loc[bad, "invoice_id"], f"UNMAPPED_{col.upper()}", raw[bad],
         "excluded" if exclude else "fixed", "" if exclude else "set to NULL")
    return mapped, bad


def _numeric(df, col, dq):
    """Cast + range-check (SPEC S2 ranges, S6 OUT_OF_RANGE_<COL>)."""
    integer, nullable, in_range = NUMERIC[col]
    raw = df[col]
    num = pd.to_numeric(raw, errors="coerce")
    ok = num.notna() & in_range(num)
    if integer:
        ok &= num == num.round()
    if nullable:
        ok |= raw.isna()
    bad = ~ok
    _log(dq, df.loc[bad, "invoice_id"], f"OUT_OF_RANGE_{col.upper()}", raw[bad], "excluded")
    num = num.where(ok)  # bad rows are excluded anyway; blank them so the cast is safe
    return (num.astype("Int64") if integer else num.round(2)), bad


def normalize(raw: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Apply S3.1-S3.3, S3.6, S3.7, S3.9 and numeric checks. Returns (clean, dq_log)."""
    dq: list[dict] = []
    df = raw.copy()
    excluded = pd.Series(False, index=df.index)

    df["status_raw"] = raw["status"]  # SPEC S2: keep original for audit
    for col, mapping in [("plan", PLAN), ("billing_cycle", CYCLE), ("status", STATUS), ("churned", CHURNED)]:
        df[col], bad = _map(df, col, mapping, dq)  # SPEC S3.1, S3.2, S3.3, S3.9
        excluded |= bad
    df["payment_method"], _ = _map(df, "payment_method", PAYMENT, dq, exclude=False)  # SPEC S3.7

    # SPEC S3.6
    has_at = df["contact_email"].str.contains("_at_", regex=False, na=False)
    _log(dq, df.loc[has_at, "invoice_id"], "EMAIL_AT_FIXED", df.loc[has_at, "contact_email"], "fixed")
    df["contact_email"] = df["contact_email"].str.replace("_at_", "@", regex=False).str.lower()
    df["email_valid"] = df["contact_email"].str.match(EMAIL_RE).fillna(False).astype(bool)  # blank -> False

    for col in NUMERIC:
        df[col], bad = _numeric(df, col, dq)
        excluded |= bad

    df["churned"] = df["churned"].astype("boolean")
    clean = df[~excluded].reset_index(drop=True)
    return clean, pd.DataFrame(dq, columns=DQ_COLUMNS)
