from __future__ import annotations
from typing import Any


MODEL_TIMEOUT_MS = 60_000
MODEL_MAX_RETRIES = 1
import os


def build_openrouter_model(model_name: str | None, api_key: str | None) -> Any:
    if os.getenv("LLM_PROVIDER") == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(
            model=os.getenv("ANTHROPIC_MODEL"),
            api_key=os.getenv("ANTHROPIC_API_KEY"),
            max_tokens=16000,
            timeout=60,
            max_retries=1,
        )

    if not model_name or not model_name.strip():
        raise ValueError("OPENROUTER_MODEL is missing.")

    if not api_key or not api_key.strip():
        raise ValueError("OPENROUTER_API_KEY is missing.")

    from langchain_openrouter import ChatOpenRouter

    return ChatOpenRouter(
        model=model_name,
        api_key=api_key,
        temperature=0,
        timeout=MODEL_TIMEOUT_MS,
        max_retries=MODEL_MAX_RETRIES,
    )

def _http_status(exc: Exception) -> int | None:
    for attribute in ("status_code", "status", "code"):
        value = getattr(exc, attribute, None)
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and 100 <= value <= 599:
            return value
        if isinstance(value, str) and value.isdigit():
            code = int(value)
            if 100 <= code <= 599:
                return code
    return None


def classify_error(exc: Exception) -> dict[str, Any]:

    name = type(exc).__name__
    status = _http_status(exc)
    lower = name.lower()

    if status in (401, 403) or "authentication" in lower or "autherror" in lower:
        return {"code": "authentication_error", "retryable": False,
              "message": "Model provider authentication or permission failed. Check the API key."}
    if status == 402:
        return {"code": "insufficient_credits", "retryable": False,
                "message": "Model provider credits or billing limits prevented this request."}
    if status == 429 or "ratelimit" in lower or "toomanyrequests" in lower:
        return {"code": "rate_limited", "retryable": True,
               "message": "Model provider rate limit reached. Retry later."}
    if status in (408, 409) or (status is not None and status >= 500):
        return {"code": "provider_unavailable", "retryable": True,
                "message": "Temporary model provider error. Try the request again later."}
    if isinstance(exc, TimeoutError) or "timeout" in lower or "timedout" in lower:
        return {"code": "model_timeout", "retryable": True,
                "message": "The model request exceeded its time limit."}
    if isinstance(exc, ConnectionError) or "connectionerror" in lower or "connecterror" in lower:
        return {"code": "connection_error", "retryable": True,
                "message": "Could not connect to the model provider."}
    if status is not None and 400 <= status < 500:
        return {"code": "invalid_request", "retryable": False,
                "message": "The model provider rejected the request. Review its parameters."}
    return {"code": "agent_error", "retryable": False,
            "message": "The agent failed; inspect the local developer trace for details."}


def invoke_agent_safely(
    agent: Any,
    payload: dict[str, Any],
    *,
    stage: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        if config is not None:
         result = agent.invoke(payload, config=config)
        else:
         result = agent.invoke(payload)
    except Exception as exc:
        return {"ok": False, "stage": stage, "error": classify_error(exc)}
    return {"ok": True, "stage": stage, "result": result}
