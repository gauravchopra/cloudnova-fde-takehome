import datetime as dt

from app.config import load_config


def test_config_matches_specs():
    cfg = load_config()
    assert cfg["fx"] == {"USD": 1.00, "EUR": 1.08, "GBP": 1.27}  # SPEC S3.5
    assert cfg["fx_mode"] == "divide"  # SPEC D7
    assert cfg["list_price"] == {"starter": 49, "pro": 99, "enterprise": 299}  # SPEC S3.10
    assert cfg["llm"]["provider"] == "ollama" and cfg["llm"]["model"] == "qwen2.5-coder:7b"  # SPEC 03 §Config
    assert "temperature" not in cfg["llm"] and cfg["llm"]["effort"] == "low"  # anthropic path (T5)
    assert cfg["query"] == {"timeout_s": 5, "max_rows": 50}  # SPEC G3, G4
    assert cfg["run_date"] == dt.date(2026, 12, 18)  # SPEC S2 is_future_dated
