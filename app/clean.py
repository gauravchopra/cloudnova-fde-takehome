"""Load + normalize raw invoices (specs/01_schema_spec.md S1, S3, S6)."""
import datetime as dt
import re
from decimal import ROUND_HALF_UP, Decimal

import pandas as pd

from app.config import load_config

# SPEC S6: dq_log columns
DQ_COLUMNS = ["source_row", "invoice_id", "rule_id", "raw_value", "action", "note"]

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


# SPEC S3.4: optional symbol, signed number with thousands commas, optional currency suffix
AMOUNT_RE = re.compile(r"^([$€£])?\s*(-?\d[\d,]*(?:\.\d+)?)\s*(USD|EUR|GBP)?$")
SYMBOL = {"$": "USD", "€": "EUR", "£": "GBP"}
CENT = Decimal("0.01")

# SPEC S3.8: tried in order (D2: NN/NN/YYYY is month-first; D1: NN-NN-YYYY is day-first)
DATE_FORMATS = [(re.compile(r"\d{4}-\d{2}-\d{2}"), "%Y-%m-%d"),
                (re.compile(r"\d{4}/\d{2}/\d{2}"), "%Y/%m/%d"),
                (re.compile(r"\d{2}/\d{2}/\d{4}"), "%m/%d/%Y"),
                (re.compile(r"\d{2}-\d{2}-\d{4}"), "%d-%m-%Y"),
                (re.compile(r"[A-Z][a-z]{2} \d{1,2} \d{4}"), "%b %d %Y")]


def load_raw(path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """SPEC S1. Returns (rows, dq_log of EXACT_DUP_DROPPED). Adds source_row (SPEC S6)."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False)  # SPEC S1.1: all strings, no inference
    data_cols = list(df.columns)
    df.insert(0, "source_row", range(1, len(df) + 1))  # SPEC S6: 1-based data row, header not counted
    dup = df.duplicated(data_cols)  # SPEC S1.3: exact dups on raw (untrimmed) values; first kept
    first = df.groupby(data_cols, sort=False)["source_row"].transform("min")
    dq: list[dict] = []
    _log(dq, df[dup], "EXACT_DUP_DROPPED", [None] * dup.sum(), "dropped",
         [f"duplicate of source_row {k}" for k in first[dup]])
    df = df[~dup].reset_index(drop=True)
    df[data_cols] = df[data_cols].apply(lambda s: s.str.strip())  # SPEC S1.2: trim first
    df[data_cols] = df[data_cols].replace("", None)  # SPEC S1.2: then empty -> NULL
    return df, pd.DataFrame(dq, columns=DQ_COLUMNS)


def _log(dq, rows, rule_id, raw, action, note=""):
    """Append one dq_log entry per row (SPEC S6). `note` may be a str or one value per row."""
    notes = [note] * len(rows) if isinstance(note, str) else note
    dq.extend({"source_row": s, "invoice_id": i, "rule_id": rule_id, "raw_value": r, "action": action, "note": n}
              for s, i, r, n in zip(rows["source_row"], rows["invoice_id"], raw, notes))


def _map(df, col, mapping, dq, exclude=True):
    """Case-insensitive map (SPEC S3). Unmapped -> dq_log; returns (mapped, bad_mask)."""
    raw = df[col]
    mapped = raw.str.lower().map(mapping)
    bad = mapped.isna() if exclude else (mapped.isna() & raw.notna())
    _log(dq, df[bad], f"UNMAPPED_{col.upper()}", raw[bad],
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
    _log(dq, df[bad], f"OUT_OF_RANGE_{col.upper()}", raw[bad], "excluded")
    num = num.where(ok)  # bad rows are excluded anyway; blank them so the cast is safe
    return (num.astype("Int64") if integer else num.round(2)), bad


def _amount(df, dq):
    """SPEC S3.4: parse, check currency marker, abs, sign from status (D5)."""
    out, unparsed, mismatch = [], [], []
    for raw, cur, status in zip(df["amount"], df["currency"], df["status"]):
        m = AMOUNT_RE.match(raw) if isinstance(raw, str) else None
        markers = ({SYMBOL[m[1]]} if m and m[1] else set()) | ({m[3]} if m and m[3] else set())
        unparsed.append(m is None)
        mismatch.append(bool(markers - {cur}))
        if m is None or markers - {cur}:
            out.append(None); continue
        value = abs(Decimal(m[2].replace(",", "")))
        out.append(-value if status == "refunded" else value)
    unparsed = pd.Series(unparsed, index=df.index)
    mismatch = pd.Series(mismatch, index=df.index) & ~unparsed
    _log(dq, df[unparsed], "BAD_AMOUNT", df.loc[unparsed, "amount"], "excluded")
    _log(dq, df[mismatch], "CURRENCY_MISMATCH", df.loc[mismatch, "amount"], "excluded",
         [f"currency={c}" for c in df.loc[mismatch, "currency"]])
    return out, unparsed | mismatch


def _to_usd(local: Decimal, currency: str, cfg) -> Decimal:
    """SPEC S3.5 / D7: divide (default) or multiply by config fx, half-up to the cent."""
    rate = Decimal(str(cfg["fx"][currency]))
    usd = local / rate if cfg["fx_mode"] == "divide" else local * rate
    return usd.quantize(CENT, ROUND_HALF_UP)


def _parse_date(value):
    """SPEC S3.8: first matching pattern wins; None if no pattern or not a real date."""
    for pattern, fmt in DATE_FORMATS:
        if isinstance(value, str) and pattern.fullmatch(value):
            try:
                return dt.datetime.strptime(value, fmt).date()
            except ValueError:
                return None
    return None


def _date(df, col, dq):
    parsed = df[col].map(_parse_date, na_action=None)
    bad = parsed.isna()
    _log(dq, df[bad], "BAD_DATE", df.loc[bad, col], "excluded", col)
    return pd.to_datetime(parsed), bad


def normalize(raw: pd.DataFrame, cfg: dict | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Apply S3.1-S3.10 and numeric checks. Returns (clean, dq_log)."""
    cfg = cfg or load_config()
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
    _log(dq, df[has_at], "EMAIL_AT_FIXED", df.loc[has_at, "contact_email"], "fixed")
    df["contact_email"] = df["contact_email"].str.replace("_at_", "@", regex=False).str.lower()
    df["email_valid"] = df["contact_email"].str.match(EMAIL_RE).fillna(False).astype(bool)  # blank -> False

    for col in NUMERIC:
        df[col], bad = _numeric(df, col, dq)
        excluded |= bad

    local, bad = _amount(df, dq)  # SPEC S3.4
    excluded |= bad
    for col in ["signup_date", "invoice_date"]:  # SPEC S3.8
        df[col], bad = _date(df, col, dq)
        excluded |= bad

    df["churned"] = df["churned"].astype("boolean")
    df["amount_local"] = local
    clean = df[~excluded].drop(columns="amount").reset_index(drop=True)

    usd = [_to_usd(a, c, cfg) for a, c in zip(clean["amount_local"], clean["currency"])]  # SPEC S3.5
    mrr = [(cfg["list_price"][p] * s * (1 - Decimal(str(d)) / 100)).quantize(CENT, ROUND_HALF_UP)  # SPEC S3.10
           for p, s, d in zip(clean["plan"], clean["seats"], clean["discount_pct"])]
    clean["amount_local"] = [float(a) for a in clean["amount_local"]]  # cast to DECIMAL(14,2) in T3
    clean["amount_usd"] = [float(u) for u in usd]
    clean["mrr_usd"] = [float(m) for m in mrr]
    clean["is_future_dated"] = clean["invoice_date"] > pd.Timestamp(cfg["run_date"])  # SPEC S2 (config.run_date)
    return clean, pd.DataFrame(dq, columns=DQ_COLUMNS)
