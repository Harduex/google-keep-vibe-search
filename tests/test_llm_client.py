"""Unit tests for LLMClient reasoning_effort parameter handling."""

from litellm.utils import get_optional_params

from app.services.llm_client import LLMClient


def test_local_openai_compatible_allows_reasoning_effort():
    caller_allowed = ["custom_flag"]
    for model in ("openai/gemma-4-12b-it", "lm_studio/gemma-4-12b-it"):
        client = LLMClient(
            model=model,
            api_base="http://localhost:1234/v1",
            api_key="lm-studio",
            local_mode=True,
        )
        kwargs = client._base_kwargs(
            reasoning_effort="none",
            allowed_openai_params=caller_allowed,
        )

        assert kwargs["reasoning_effort"] == "none"
        assert kwargs["allowed_openai_params"] == ["custom_flag", "reasoning_effort"]
        assert "drop_params" not in kwargs

    assert caller_allowed == ["custom_flag"]

    # Ensure dedup when caller already includes reasoning_effort
    dedup_kwargs = LLMClient(
        model="openai/gemma-4-12b-it",
        api_base="http://localhost:1234/v1",
        api_key="lm-studio",
        local_mode=True,
    )._base_kwargs(
        reasoning_effort="none",
        allowed_openai_params=["reasoning_effort"],
    )
    assert dedup_kwargs["allowed_openai_params"] == ["reasoning_effort"]

    # Pass through real LiteLLM optional-param mapping for OpenAI-compatible LM Studio
    lm_kwargs = {k: v for k, v in dedup_kwargs.items() if k not in {"model", "api_base", "api_key"}}
    mapped = get_optional_params(
        model="gemma-4-12b-it",
        custom_llm_provider="openai",
        **lm_kwargs,
    )
    assert mapped["reasoning_effort"] == "none"


def test_ollama_maps_reasoning_effort_without_allowed_openai_params():
    client = LLMClient(
        model="ollama_chat/gemma-4-12b-it",
        api_base="http://localhost:11434",
        local_mode=True,
    )
    kwargs = client._base_kwargs(reasoning_effort="none")

    assert kwargs["reasoning_effort"] == "none"
    assert kwargs["drop_params"] is True
    assert "allowed_openai_params" not in kwargs

    lm_kwargs = {k: v for k, v in kwargs.items() if k not in {"model", "api_base", "api_key"}}
    mapped = get_optional_params(
        model="gemma-4-12b-it",
        custom_llm_provider="ollama_chat",
        **lm_kwargs,
    )
    assert mapped["think"] is False
    assert "reasoning_effort" not in mapped


def test_hosted_provider_drops_unsupported_reasoning_effort():
    client = LLMClient(
        model="openai/gpt-4o",
        api_key="sk-test",
        local_mode=False,
    )
    kwargs = client._base_kwargs(reasoning_effort="none")

    assert kwargs["reasoning_effort"] == "none"
    assert kwargs["drop_params"] is True
    assert "allowed_openai_params" not in kwargs

    lm_kwargs = {k: v for k, v in kwargs.items() if k not in {"model", "api_base", "api_key"}}
    mapped = get_optional_params(
        model="gpt-4o",
        custom_llm_provider="openai",
        **lm_kwargs,
    )
    assert "reasoning_effort" not in mapped


def test_base_kwargs_unchanged_without_reasoning_effort():
    local_client = LLMClient(
        model="openai/gemma-4-12b-it",
        api_base="http://localhost:1234/v1",
        api_key="lm-studio",
        local_mode=True,
    )
    hosted_client = LLMClient(
        model="openai/gpt-4o",
        api_key="sk-test",
        local_mode=False,
    )

    for kwargs in (local_client._base_kwargs(), hosted_client._base_kwargs()):
        assert "reasoning_effort" not in kwargs
        assert "allowed_openai_params" not in kwargs
        assert "drop_params" not in kwargs
