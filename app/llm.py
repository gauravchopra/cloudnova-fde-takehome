"""LLM provider adapter (specs/03_query_agent_spec.md Config): ollama (default, local) or anthropic (optional).

Both expose the same two methods, so ask() never sees a provider:
    complete_json(system, user, schema) -> dict
    complete_text(system, user) -> str
"""
import json
import os
import urllib.error
import urllib.request

from app.config import ROOT


class LLMError(Exception):
    """The provider could not produce a usable reply (unreachable, bad JSON, API error)."""


class ConfigError(LLMError):
    """Provider misconfigured, e.g. provider=anthropic without ANTHROPIC_API_KEY."""


class LLMRefusal(Exception):
    """The model declined the request -> Answer.status='refused' (SPEC G5)."""


class OllamaClient:
    """Local Ollama /api/chat. `format` takes a JSON schema for structured output. Data never leaves the host."""

    def __init__(self, cfg: dict):
        llm = cfg["llm"]
        self.model, self.base_url, self.timeout = llm["model"], llm["base_url"].rstrip("/"), llm["timeout_s"]

    def _chat(self, system: str, user: str, fmt=None) -> str:
        payload = {"model": self.model, "stream": False,
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                   "options": {"temperature": 0}}  # deterministic decoding (supported locally, unlike Sonnet 5.5)
        if fmt is not None:
            payload["format"] = fmt
        request = urllib.request.Request(f"{self.base_url}/api/chat", data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                body = json.load(resp)
        except urllib.error.HTTPError as e:
            raise LLMError(f"ollama HTTP {e.code}: {e.read().decode(errors='replace')[:200]}") from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise LLMError(f"ollama not reachable at {self.base_url} ({e}); is `ollama serve` running?") from None
        return body["message"]["content"]

    def complete_json(self, system: str, user: str, schema: dict) -> dict:
        text = self._chat(system, user, fmt=schema)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise LLMError(f"ollama returned invalid JSON: {text[:200]}") from None

    def complete_text(self, system: str, user: str) -> str:
        return self._chat(system, user).strip()


class AnthropicClient:
    """Optional path. Key from .env only (SPEC 03 Config); no temperature (Sonnet 5.5 rejects it), effort instead."""

    def __init__(self, cfg: dict, sdk=None):
        llm = cfg["llm"]
        self.model, self.effort, self.max_tokens = llm["model"], llm["effort"], llm["max_tokens"]
        if sdk is None:
            from dotenv import load_dotenv
            import anthropic
            load_dotenv(ROOT / ".env")
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise ConfigError("provider=anthropic needs ANTHROPIC_API_KEY in .env (see .env.example)")
            sdk = anthropic.Anthropic()
        self.sdk = sdk

    def _create(self, system: str, user: str, output_config: dict) -> str:
        import anthropic
        try:
            response = self.sdk.messages.create(model=self.model, max_tokens=self.max_tokens, system=system,
                                                messages=[{"role": "user", "content": user}],
                                                output_config=output_config)
        except anthropic.AnthropicError as e:
            raise LLMError(f"anthropic: {e}") from None
        if response.stop_reason == "refusal":
            raise LLMRefusal("the model declined this request")
        return next(b.text for b in response.content if b.type == "text")

    def complete_json(self, system: str, user: str, schema: dict) -> dict:
        fmt = {"effort": self.effort, "format": {"type": "json_schema", "schema": schema}}
        return json.loads(self._create(system, user, fmt))  # structured output guarantees valid JSON

    def complete_text(self, system: str, user: str) -> str:
        return self._create(system, user, {"effort": self.effort}).strip()


PROVIDERS = {"ollama": OllamaClient, "anthropic": AnthropicClient}


def make_client(cfg: dict):
    provider = cfg["llm"]["provider"]
    if provider not in PROVIDERS:
        raise ConfigError(f"llm.provider must be one of {sorted(PROVIDERS)}, got {provider!r}")
    return PROVIDERS[provider](cfg)
