import io
import json
from types import SimpleNamespace

import pytest

from app.config import load_config
from app.llm import AnthropicClient, ConfigError, LLMError, LLMRefusal, OllamaClient, make_client

SCHEMA = {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}


def cfg_with(**llm):
    base = load_config()
    return {**base, "llm": {**base["llm"], **llm}}


# ---------- provider selection (SPEC 03 Config) ----------

def test_default_provider_is_local_ollama():
    client = make_client(load_config())
    assert isinstance(client, OllamaClient) and client.base_url == "http://localhost:11434"


def test_unknown_provider_rejected():
    with pytest.raises(ConfigError, match="llm.provider"):
        make_client(cfg_with(provider="openai"))


def test_anthropic_requires_key_from_env(monkeypatch):  # key from .env only, checked before any request
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        make_client(cfg_with(provider="anthropic", model="claude-sonnet-5-5"))


# ---------- ollama adapter ----------

@pytest.fixture
def ollama_reply(monkeypatch):
    """Capture the /api/chat request and return a canned reply."""
    seen = {}

    def fake_urlopen(request, timeout):
        seen["url"], seen["timeout"], seen["payload"] = request.full_url, timeout, json.loads(request.data)
        return io.BytesIO(json.dumps({"message": {"content": seen["content"]}}).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    return seen


def test_ollama_json_uses_schema_format(ollama_reply):
    ollama_reply["content"] = '{"sql": "SELECT 1"}'
    out = OllamaClient(load_config()).complete_json("sys", "q", SCHEMA)
    p = ollama_reply["payload"]
    assert out == {"sql": "SELECT 1"} and ollama_reply["url"] == "http://localhost:11434/api/chat"
    assert p["format"] == SCHEMA and p["stream"] is False and p["model"] == "qwen2.5-coder:7b"
    assert p["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "q"}]
    assert p["options"]["temperature"] == 0 and ollama_reply["timeout"] == 120


def test_ollama_text_has_no_format(ollama_reply):
    ollama_reply["content"] = "  $8.2M refunded.  "
    assert OllamaClient(load_config()).complete_text("sys", "q") == "$8.2M refunded."
    assert "format" not in ollama_reply["payload"]


def test_ollama_invalid_json_is_llm_error(ollama_reply):
    ollama_reply["content"] = "not json"
    with pytest.raises(LLMError, match="invalid JSON"):
        OllamaClient(load_config()).complete_json("sys", "q", SCHEMA)


def test_ollama_unreachable_is_llm_error():
    client = OllamaClient(cfg_with(base_url="http://127.0.0.1:9", timeout_s=2))  # nothing listens on port 9
    with pytest.raises(LLMError, match="not reachable"):
        client.complete_text("sys", "q")


# ---------- anthropic adapter (fake SDK; no network) ----------

class FakeSDK:
    def __init__(self, stop_reason, text):
        self.calls = []
        self.messages = SimpleNamespace(create=lambda **kw: self.calls.append(kw) or SimpleNamespace(
            stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)]))


def test_anthropic_json_request_shape():
    sdk = FakeSDK("end_turn", '{"sql": "SELECT 1"}')
    out = AnthropicClient(cfg_with(provider="anthropic", model="claude-sonnet-5-5"), sdk=sdk).complete_json(
        "sys", "q", SCHEMA)
    call = sdk.calls[0]
    assert out == {"sql": "SELECT 1"} and "temperature" not in call  # Sonnet 5.5 rejects temperature
    assert call["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}}
    assert call["system"] == "sys" and call["messages"] == [{"role": "user", "content": "q"}]


def test_anthropic_refusal_raises():
    client = AnthropicClient(cfg_with(provider="anthropic", model="claude-sonnet-5-5"), sdk=FakeSDK("refusal", ""))
    with pytest.raises(LLMRefusal):
        client.complete_text("sys", "q")
