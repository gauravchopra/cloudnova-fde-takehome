import duckdb
import pytest

from app.build import build
from app.config import ROOT, load_config
from app.views import VIEWS
from evals.reference_answers import answers
from evals.run import matches, run_metric_layer

INVOICE_VIEW_COLS = ["invoice_id", "account_id", "account_name", "region", "plan", "billing_cycle", "currency",
                     "invoice_date", "year", "amount_usd", "status"]
EXPECTED_COLS = {  # SPEC M1-M5 (M2/M5 reuse M1's columns, T4 decision)
    "v_revenue": INVOICE_VIEW_COLS, "v_refunds": INVOICE_VIEW_COLS, "v_receivables_at_risk": INVOICE_VIEW_COLS,
    "v_account_mrr": ["account_id", "account_name", "region", "plan", "mrr_usd", "is_active", "churned", "csat_score"],
    "v_churn_by_plan": ["plan", "accounts", "churned_accounts", "churn_rate"],
}


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "views.duckdb"
    build({**load_config(), "db": {"path": str(path)}})
    return path


def test_views_and_columns(db):  # SPEC 02
    assert {v[0] for v in VIEWS} == set(EXPECTED_COLS)
    with duckdb.connect(str(db), read_only=True) as con:
        for name, cols in EXPECTED_COLS.items():
            assert [d[0] for d in con.execute(f"SELECT * FROM {name} LIMIT 0").description] == cols


@pytest.mark.parametrize("view,statuses", [("v_revenue", {"paid", "refunded"}), ("v_refunds", {"refunded"}),
                                           ("v_receivables_at_risk", {"pending", "failed"})])
def test_view_filters(db, view, statuses):  # SPEC M1, M2, M5
    with duckdb.connect(str(db), read_only=True) as con:
        assert {r[0] for r in con.execute(f"SELECT DISTINCT status FROM {view}").fetchall()} == statuses


def test_refunds_stay_negative(db):  # SPEC M2 / D5
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute("SELECT max(amount_usd) < 0 FROM v_refunds").fetchall() == [(True,)]


def test_metric_layer_evals_pass(db):  # SPEC 04 metric layer, E1-E6 vs oracle
    results = run_metric_layer(db, answers(ROOT / load_config()["data"]["raw_path"]))
    assert [r["id"] for r in results if not r["passed"]] == []


def test_matches_is_strict():  # rankings/ids exact, floats within tolerance
    assert matches([["APAC", 1.0], ["NA", 2.0]], [["APAC", 1.4], ["NA", 2.0]], 1.0)
    assert not matches([["NA", 2.0], ["APAC", 1.0]], [["APAC", 1.0], ["NA", 2.0]], 1.0)  # order matters
    assert not matches([None], [False], 1.0)  # unknown CSAT is not "fine" (glossary rule 4)
    assert not matches(10.0, 8.0, 1.0)


def test_oracle_matches_spec_table():  # SPEC 04 expected column; oracle only, no pipeline code
    ref = answers(ROOT / load_config()["data"]["raw_path"])
    assert ref["Q1_recognized_revenue_2024_usd"] == pytest.approx(27_823_962.36, abs=0.005)
    assert ref["Q1b_paid_only_gross_2024_usd"] == pytest.approx(29_595_624.38, abs=0.005)
    assert next(iter(ref["Q2_avg_mrr_per_active_account_by_region"].items())) == ("APAC", 6147.30)
    assert next(iter(ref["Q2b_avg_mrr_all_accounts_by_region"].items())) == ("APAC", 5987.57)
    assert (ref["Q3_refund_count"], ref["Q3_refunds_usd"]) == (292, pytest.approx(-8_200_645.87, abs=0.005))
    assert ref["Q4_churn_rate_by_plan"] == {"enterprise": 0.2192, "pro": 0.1977, "starter": 0.1881}
    top5 = ref["Q5_top5_by_account_id"]
    assert [a["account_id"] for a in top5] == ["ACC-9893", "ACC-3142", "ACC-1214", "ACC-6728", "ACC-5719"]
    assert [a["flag_csat_le_2"] for a in top5[:2]] == [None, True]
    assert top5[0]["revenue_usd"] == 845_500.00 and top5[1]["revenue_usd"] == 764_777.50
    assert ref["Q6_stuck_count"] == {"pending": 498, "failed": 396}
    assert ref["Q6_exposed_usd"] == pytest.approx(26_458_551.07, abs=0.005)
