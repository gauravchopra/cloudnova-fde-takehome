import datetime as dt

from app.config import load_config


def test_config_matches_specs():
    cfg = load_config()
    assert cfg["fx"] == {"USD": 1.00, "EUR": 1.08, "GBP": 1.27}  # SPEC S3.5
    assert cfg["fx_mode"] == "divide"  # SPEC D7
    assert cfg["list_price"] == {"starter": 49, "pro": 99, "enterprise": 299}  # SPEC S3.10
    assert cfg["llm"]["temperature"] == 0  # SPEC 03 §Config
    assert cfg["run_date"] == dt.date(2026, 12, 18)  # SPEC S2 is_future_dated
