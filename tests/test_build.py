import duckdb
import pandas as pd
import pytest

from app.build import AcceptanceError, acceptance_checks, build, build_accounts, dedup_near
from app.clean import load_raw, normalize
from app.config import load_config
from tests.test_clean import write_csv


def clean_rows(tmp_path, rows):
    raw, _ = load_raw(write_csv(tmp_path, rows))
    return normalize(raw)[0]


@pytest.mark.parametrize("statuses,winner", [
    (["paid", "Refund"], "refunded"), (["pending", "PAID"], "paid"), (["paid", "void"], "void"),
    (["failed", "paid"], "paid"), (["pending", "failed"], "failed"),
])
def test_near_dup_precedence(tmp_path, statuses, winner):  # SPEC S4.2
    inv, dq = dedup_near(clean_rows(tmp_path, [{"status": s} for s in statuses]))
    assert len(inv) == 1 and inv.loc[0, "status"] == winner and inv.loc[0, "had_status_conflict"]
    assert dq[["rule_id", "action"]].values.tolist() == [["NEAR_DUP_DROPPED", "dropped"]]


def test_near_dup_tie_keeps_first_in_file(tmp_path):  # SPEC S4.2 tie rule
    inv, dq = dedup_near(clean_rows(tmp_path, [{"status": "completed"}, {"status": "PAID"},
                                               {"invoice_id": "INV-2"}]))
    row = inv.set_index("invoice_id").loc["INV-1"]
    assert row.status_raw == "completed" and not row.had_status_conflict and row.source_row == 1
    assert dq[["source_row", "raw_value", "note"]].values.tolist() == [[2, "PAID", "kept source_row 1 (paid)"]]
    assert inv.invoice_id.is_unique  # SPEC S4.3


def test_accounts_latest_invoice(tmp_path):  # SPEC S5
    inv = clean_rows(tmp_path, [
        {"invoice_id": "INV-1", "invoice_date": "2024-01-01", "signup_date": "2023-05-01", "plan": "pro"},
        {"invoice_id": "INV-3", "invoice_date": "2024-06-01", "plan": "starter", "churned": "yes"},
        {"invoice_id": "INV-2", "invoice_date": "2024-06-01", "plan": "enterprise", "csat_score": ""},
    ])
    acc = build_accounts(dedup_near(inv)[0]).iloc[0]
    assert acc.plan == "starter" and acc.churned and not acc.is_active  # same date -> INV-3 > INV-2
    assert acc.invoice_count == 3 and acc.first_signup_date == pd.Timestamp("2023-05-01")


def test_accounts_null_csat_from_latest(tmp_path):  # SPEC S5: latest invoice's csat, even if NULL
    inv = clean_rows(tmp_path, [{"invoice_id": "INV-1", "invoice_date": "2024-01-01", "csat_score": "5"},
                                {"invoice_id": "INV-2", "invoice_date": "2024-02-01", "csat_score": ""}])
    assert pd.isna(build_accounts(inv).loc[0, "csat_score"])


def _ok_frame(tmp_path):
    inv, dq = dedup_near(clean_rows(tmp_path, [{"amount": "245.00", "seats": "5", "plan": "starter"}]))
    return inv, dq, {**load_config(), "data": {**load_config()["data"], "expected_rows": 1}}


def test_acceptance_passes(tmp_path):  # SPEC S7
    inv, dq, cfg = _ok_frame(tmp_path)
    assert acceptance_checks(1, inv, dq, cfg) == []


@pytest.mark.parametrize("breakage,message", [
    (lambda inv, cfg: (inv, {**cfg, "data": {**cfg["data"], "expected_rows": 2}}), "row count"),
    (lambda inv, cfg: (pd.concat([inv, inv]), {**cfg, "data": {**cfg["data"], "expected_rows": 2}}), "not unique"),
    (lambda inv, cfg: (inv.assign(region=None), cfg), "NULLs in non-nullable"),
    (lambda inv, cfg: (inv.assign(amount_local=-1.0), cfg), "sign"),
    (lambda inv, cfg: (inv.assign(amount_usd=inv.amount_usd * 1.08 * 1.08), cfg), "reconciliation"),
])
def test_acceptance_failures(tmp_path, breakage, message):  # SPEC S7
    inv, dq, cfg = _ok_frame(tmp_path)
    inv, cfg = breakage(inv, cfg)
    assert any(message in f for f in acceptance_checks(len(inv), inv, dq, cfg))


def test_row_reconciliation_check(tmp_path):  # SPEC S7: raw = clean + dropped + excluded
    inv, dq, cfg = _ok_frame(tmp_path)
    assert any("do not reconcile" in f for f in acceptance_checks(2, inv, dq, cfg))


def _cfg_for(tmp_path, rows, expected):
    base = load_config()
    return {**base, "data": {"raw_path": str(write_csv(tmp_path, rows)), "expected_rows": expected},
            "db": {"path": str(tmp_path / "t.duckdb")}}


def test_build_end_to_end_small(tmp_path):  # SPEC S4-S7: exact dup + near dup + excluded row reconcile
    ok = {"amount": "495.00"}  # pro x 5 seats = 495, so the S7 FX reconciliation passes
    rows = [{**ok, "invoice_id": "INV-1"}, {**ok, "invoice_id": "INV-1"},  # exact dup
            {**ok, "invoice_id": "INV-2", "status": "paid"},
            {**ok, "invoice_id": "INV-2", "status": "refunded"},  # near dup
            {"invoice_id": "INV-3", "plan": "mystery"}]  # excluded
    summary = build(_cfg_for(tmp_path, rows, 2))
    assert "Rows: raw 5 = clean 2 + dropped 2 + excluded 1" in summary
    with duckdb.connect(str(tmp_path / "t.duckdb"), read_only=True) as con:
        assert con.execute("select invoice_id, status from invoices_clean order by 1").fetchall() == [
            ("INV-1", "paid"), ("INV-2", "refunded")]
        assert con.execute("select count(*) from accounts").fetchall() == [(1,)]
        assert sorted(r[0] for r in con.execute("select rule_id from dq_log").fetchall()) == [
            "EXACT_DUP_DROPPED", "NEAR_DUP_DROPPED", "UNMAPPED_PLAN"]


def test_build_fails_without_writing(tmp_path):  # SPEC S7: pipeline fails, nothing written
    with pytest.raises(AcceptanceError, match="row count"):
        build(_cfg_for(tmp_path, [{}], 99))
    assert not (tmp_path / "t.duckdb").exists()


def test_build_real_file(tmp_path):  # counts from D3/D4 and raw profiling, not from build output
    cfg = {**load_config(), "db": {"path": str(tmp_path / "real.duckdb")}}
    summary = build(cfg)
    assert "Rows: raw 5,125 = clean 5,000 + dropped 125 + excluded 0" in summary
    with duckdb.connect(str(tmp_path / "real.duckdb"), read_only=True) as con:
        q = lambda sql: con.execute(sql).fetchall()[0][0]
        assert q("select count(*) from invoices_clean") == 5000  # SPEC S7
        assert q("select count(*) from dq_log where rule_id = 'EXACT_DUP_DROPPED'") == 82  # D3
        assert q("select count(*) from dq_log where rule_id = 'NEAR_DUP_DROPPED'") == 43  # D4
        assert q("select count(*) from invoices_clean where had_status_conflict") == 16  # D4
        assert q("select count(*) from accounts") == 3815  # D6
        assert q("select count(*) from invoices_clean where is_future_dated") == 79  # overview Q3
