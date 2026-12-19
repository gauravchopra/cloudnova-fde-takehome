import pandas as pd
import pytest

from app.clean import load_raw, normalize
from app.config import ROOT, load_config

COLS = ["invoice_id", "account_id", "account_name", "contact_email", "region", "industry", "plan",
        "billing_cycle", "seats", "currency", "amount", "discount_pct", "status", "payment_method",
        "signup_date", "invoice_date", "churned", "csat_score", "support_tickets"]
BASE = dict(invoice_id="INV-1", account_id="ACC-1", account_name="Acme", contact_email="a@b.com",
            region="NA", industry="Retail", plan="pro", billing_cycle="monthly", seats="5", currency="USD",
            amount="100", discount_pct="0", status="paid", payment_method="ach", signup_date="2024-01-01",
            invoice_date="2024-02-01", churned="no", csat_score="4", support_tickets="0")


def write_csv(tmp_path, rows):
    p = tmp_path / "in.csv"
    pd.DataFrame([{**BASE, **r} for r in rows], columns=COLS).to_csv(p, index=False)
    return p


def run(tmp_path, rows):
    return normalize(load_raw(write_csv(tmp_path, rows))[0])


def test_load_trims_then_nulls_and_drops_exact_dups(tmp_path):  # SPEC S1.1-S1.3
    p = write_csv(tmp_path, [{"plan": " Starter ", "industry": "   "}, {"plan": " Starter ", "industry": "   "},
                             {"invoice_id": "INV-2", "plan": "Starter"}])
    df, dq = load_raw(p)
    assert len(df) == 2  # exact dup on raw values dropped; INV-2 differs raw
    assert list(df.source_row) == [1, 3]  # SPEC S6: original 1-based row numbers kept
    assert dq[["source_row", "rule_id", "action", "note"]].values.tolist() == [
        [2, "EXACT_DUP_DROPPED", "dropped", "duplicate of source_row 1"]]
    assert df.loc[0, "plan"] == "Starter" and pd.isna(df.loc[0, "industry"])
    data = df.drop(columns="source_row")
    assert (data.map(lambda v: isinstance(v, str)) | data.isna()).all().all()  # no type inference


@pytest.mark.parametrize("col,raw,expected", [
    ("plan", "Tier 1", "starter"), ("plan", " Starter ", "starter"), ("plan", "Professional", "pro"),
    ("plan", "ENT", "enterprise"), ("billing_cycle", "yearly", "annual"), ("billing_cycle", "Monthly", "monthly"),
    ("status", "Complete", "paid"), ("status", "in_review", "pending"), ("status", "declined", "failed"),
    ("status", "charged_back", "refunded"), ("status", "canceled", "void"),
    ("payment_method", "Wire Transfer", "wire"), ("payment_method", "Credit Card", "credit_card"),
    ("churned", "Y", True), ("churned", "FALSE", False),
])
def test_mappings(tmp_path, col, raw, expected):  # SPEC S3.1, S3.2, S3.3, S3.7, S3.9
    clean, dq = run(tmp_path, [{col: raw}])
    assert clean.loc[0, col] == expected and dq.empty


def test_status_raw_kept(tmp_path):  # SPEC S2 status_raw
    clean, _ = run(tmp_path, [{"status": "PAID"}])
    assert clean.loc[0, "status_raw"] == "PAID"


@pytest.mark.parametrize("col", ["plan", "billing_cycle", "status", "churned"])
def test_unmapped_excluded(tmp_path, col):  # SPEC S3 unmapped rule
    clean, dq = run(tmp_path, [{col: "mystery"}, {"invoice_id": "INV-2"}])
    assert list(clean.invoice_id) == ["INV-2"]
    assert dq.to_dict("records") == [{"source_row": 1, "invoice_id": "INV-1", "rule_id": f"UNMAPPED_{col.upper()}",
                                      "raw_value": "mystery", "action": "excluded", "note": ""}]


def test_unmapped_payment_method_nulled_and_kept(tmp_path):  # SPEC S3.7 / S6
    clean, dq = run(tmp_path, [{"payment_method": "cheque"}, {"invoice_id": "INV-2", "payment_method": ""}])
    assert len(clean) == 2 and clean.payment_method.isna().all()
    assert list(dq.rule_id) == ["UNMAPPED_PAYMENT_METHOD"] and list(dq.action) == ["fixed"]  # blank not logged


def test_email(tmp_path):  # SPEC S3.6
    clean, dq = run(tmp_path, [{"contact_email": "Billing_at_Acme.com"},
                               {"invoice_id": "INV-2", "contact_email": ""},
                               {"invoice_id": "INV-3", "contact_email": "not-an-email"}])
    assert clean.loc[0, "contact_email"] == "billing@acme.com" and clean.loc[0, "email_valid"]
    assert pd.isna(clean.loc[1, "contact_email"]) and not clean.loc[1, "email_valid"]
    assert clean.loc[2, "contact_email"] == "not-an-email" and not clean.loc[2, "email_valid"]
    assert list(dq.rule_id) == ["EMAIL_AT_FIXED"]  # invalid emails are not logged


@pytest.mark.parametrize("col,raw", [("seats", "0"), ("seats", "2.5"), ("seats", "abc"), ("seats", ""),
                                     ("discount_pct", "100"), ("discount_pct", "-1"), ("csat_score", "6"),
                                     ("support_tickets", "-1")])
def test_numeric_out_of_range_excluded(tmp_path, col, raw):  # SPEC S2 ranges / S6
    clean, dq = run(tmp_path, [{col: raw}])
    assert clean.empty and list(dq.rule_id) == [f"OUT_OF_RANGE_{col.upper()}"]


def test_numeric_casts_and_blank_csat_allowed(tmp_path):  # SPEC S2
    clean, dq = run(tmp_path, [{"seats": "12", "discount_pct": "15", "csat_score": ""}])
    assert clean.loc[0, "seats"] == 12 and clean.loc[0, "discount_pct"] == 15 and pd.isna(clean.loc[0, "csat_score"])
    assert dq.empty


def test_real_file():  # counts from raw-value profiling of the provided CSV, not pipeline output
    raw, load_dq = load_raw(ROOT / load_config()["data"]["raw_path"])
    assert len(raw) == 5043 and len(load_dq) == 82  # SPEC S1.3: 5,125 - 82 exact dups (D3)
    clean, dq = normalize(raw)
    assert len(clean) == 5043  # nothing unmapped / out of range today
    assert set(dq.rule_id) == {"EMAIL_AT_FIXED"}
    assert len(dq) == 140  # 142 `_at_` emails in the raw file, 140 after S1.3 dedup (counted on raw CSV)
    assert clean.email_valid.sum() == clean.contact_email.notna().sum()  # every non-blank email valid after fix


@pytest.mark.parametrize("raw,currency,status,expected", [
    ("$-4,900.00", "USD", "refunded", -4900.00), ("122,500.00 USD", "USD", "paid", 122500.00),
    ("€9.5", "EUR", "paid", 9.50), ("31432", "USD", "paid", 31432.00), ("£1,555.75", "GBP", "pending", 1555.75),
    ("4900.00", "USD", "Refund", -4900.00),  # positive refund made negative (D5)
    ("-1960.00", "USD", "completed", 1960.00),  # negative non-refund made positive (D5)
])
def test_amount_local(tmp_path, raw, currency, status, expected):  # SPEC S3.4
    clean, dq = run(tmp_path, [{"amount": raw, "currency": currency, "status": status}])
    assert clean.loc[0, "amount_local"] == expected and dq.empty


@pytest.mark.parametrize("raw,rule", [("€100.00", "CURRENCY_MISMATCH"), ("100.00 GBP", "CURRENCY_MISMATCH"),
                                      ("n/a", "BAD_AMOUNT"), ("", "BAD_AMOUNT"), ("1.2.3", "BAD_AMOUNT")])
def test_amount_rejected(tmp_path, raw, rule):  # SPEC S3.4 / S6
    clean, dq = run(tmp_path, [{"amount": raw, "currency": "USD"}])
    assert clean.empty and list(dq.rule_id) == [rule] and list(dq.action) == ["excluded"]


@pytest.mark.parametrize("mode,expected", [("divide", 100.00), ("multiply", 116.64)])
def test_amount_usd_fx_mode(tmp_path, mode, expected):  # SPEC S3.5 / D7
    cfg = {**load_config(), "fx_mode": mode}
    clean, _ = normalize(load_raw(write_csv(tmp_path, [{"amount": "108.00", "currency": "EUR"}]))[0], cfg)
    assert clean.loc[0, "amount_usd"] == expected


def test_amount_usd_rounds_half_up(tmp_path):  # SPEC S3.5 rounding
    clean, _ = run(tmp_path, [{"amount": "0.27", "currency": "EUR"}])  # 0.27 / 1.08 = 0.25 exactly
    assert clean.loc[0, "amount_usd"] == 0.25
    clean, _ = run(tmp_path, [{"amount": "1.00", "currency": "GBP"}])  # 0.787... -> 0.79
    assert clean.loc[0, "amount_usd"] == 0.79


@pytest.mark.parametrize("raw,expected", [
    ("2024-03-05", "2024-03-05"), ("2024/03/05", "2024-03-05"),
    ("03/05/2024", "2024-03-05"),  # D2: month first
    ("05-03-2024", "2024-03-05"),  # D1: day first
    ("Mar 5 2024", "2024-03-05"), ("Mar 05 2024", "2024-03-05"),
])
def test_dates(tmp_path, raw, expected):  # SPEC S3.8
    clean, dq = run(tmp_path, [{"invoice_date": raw, "signup_date": raw}])
    assert clean.loc[0, "invoice_date"] == pd.Timestamp(expected) == clean.loc[0, "signup_date"] and dq.empty


@pytest.mark.parametrize("col", ["signup_date", "invoice_date"])
@pytest.mark.parametrize("raw", ["13/45/2024", "2024.03.05", "March 5 2024", ""])
def test_bad_date_excluded(tmp_path, col, raw):  # SPEC S3.8
    clean, dq = run(tmp_path, [{col: raw}])
    assert clean.empty and len(dq) == 1
    row = dq.iloc[0]
    assert (row.rule_id, row.action, row.note) == ("BAD_DATE", "excluded", col)
    assert row.raw_value == raw if raw else pd.isna(row.raw_value)


def test_mrr(tmp_path):  # SPEC S3.10: independent of billing cycle and currency
    clean, _ = run(tmp_path, [{"plan": "Enterprise", "seats": "10", "discount_pct": "15", "billing_cycle": "annual",
                               "currency": "EUR"}])
    assert clean.loc[0, "mrr_usd"] == 2541.50  # 299 * 10 * 0.85


@pytest.mark.parametrize("date,future", [("2026-12-18", False), ("2026-12-19", True)])
def test_is_future_dated(tmp_path, date, future):  # SPEC S2: invoice_date > config.run_date
    clean, _ = run(tmp_path, [{"invoice_date": date}])
    assert bool(clean.loc[0, "is_future_dated"]) is future


def test_real_file_t2():
    clean, dq = normalize(load_raw(ROOT / load_config()["data"]["raw_path"])[0])
    assert not dq.rule_id.isin(["BAD_DATE", "BAD_AMOUNT", "CURRENCY_MISMATCH"]).any()
    assert ((clean.status == "refunded") == (clean.amount_local < 0)).all()  # D5 sign rule
