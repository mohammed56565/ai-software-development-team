import sys
from types import SimpleNamespace
from core.llm_provider import (
    MODEL_MAX_RETRIES,
    MODEL_TIMEOUT_MS,
    build_openrouter_model,
    classify_error,
    invoke_agent_safely,)


class ProviderError(Exception):
    def __init__(self, status_code, message="secret should not leak"):
        super().__init__(message)
        self.status_code = status_code


class FakeAgent:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = 0

    def invoke(self, payload, config=None):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


def test_timeout_is_retryable():
    assert classify_error(TimeoutError("secret"))["code"] == "model_timeout"
    assert classify_error(TimeoutError("secret"))["retryable"] is True


def test_rate_limit_is_retryable():
    assert classify_error(ProviderError(429))["code"] == "rate_limited"
    assert classify_error(ProviderError(429))["message"] == "Model provider rate limit reached. Retry later."


def test_provider_error_is_retryable():
    assert classify_error(ProviderError(503))["code"] == "provider_unavailable"


def test_authentication_error_is_not_retryable():
    report = classify_error(ProviderError(401))
    assert report["message"] == "Model provider authentication or permission failed. Check the API key."
    assert report["code"] == "authentication_error"
    assert report["retryable"] is False


def test_credits_error_is_not_retryable():
    assert classify_error(ProviderError(402))["code"] == "insufficient_credits"
    assert classify_error(ProviderError(402))["message"] == "Model provider credits or billing limits prevented this request."


def test_agent_success():
    agent = FakeAgent(result={"structured_response": "ok"})
    response = invoke_agent_safely(agent, {"messages": []}, stage="planner")
    assert response["ok"] is True
    assert response["result"]["structured_response"] == "ok"
    assert agent.calls == 1


def test_agent_failure_is_safe_and_never_retried():
    agent = FakeAgent(error=ProviderError(429, "sk-test-secret"))
    response = invoke_agent_safely(agent, {"messages": []}, stage="planner")
    assert response["ok"] is False
    assert response["error"]["code"] == "rate_limited"
    assert "sk-test-secret" not in str(response)
    assert agent.calls == 1


def test_constructor_config_without_real_api(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    captured = {}

    def fake_chat_openrouter(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(**kwargs)

    monkeypatch.setitem(
        sys.modules,
        "langchain_openrouter",
        SimpleNamespace(ChatOpenRouter=fake_chat_openrouter),
    )
    model = build_openrouter_model("example/model", "test-key")
    assert model.timeout == MODEL_TIMEOUT_MS == 60_000
    assert model.max_retries == MODEL_MAX_RETRIES == 1
    assert model.model == "example/model"


def test_missing_key_fails_fast(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    try:
        build_openrouter_model("example/model", "")
    except ValueError as exc:
        assert "OPENROUTER_API_KEY" in str(exc)
    else:
        raise AssertionError("Expected ValueError")


def test_anthropic_constructor_config_without_real_api(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    monkeypatch.setitem(
        sys.modules,
        "langchain_anthropic",
        SimpleNamespace(ChatAnthropic=lambda **kwargs: SimpleNamespace(**kwargs)),
    )

    model = build_openrouter_model(None, None)
    assert model.model == "claude-sonnet-5"
    assert model.api_key == "test-key"
    assert model.timeout == 60
    assert model.max_retries == 1
    assert model.max_tokens == 16000