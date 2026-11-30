"""Model factory for building PydanticAI models."""

from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from app.core.config import settings
from app.services.llm_client import is_local_provider, validate_provider_endpoint


def build_agent_model() -> OpenAIChatModel:
    base_url = settings.resolved_api_base_url
    local_mode = is_local_provider(settings.llm_provider, base_url)
    validate_provider_endpoint(settings.llm_model, base_url, local_mode=local_mode)
    if not local_mode and not settings.llm_api_key:
        raise ValueError("Hosted LLM provider requires LLM_API_KEY to be configured")
    if settings.llm_provider.lower() == "ollama" and not base_url.endswith("/v1"):
        base_url = base_url + "/v1"  # Ollama's OpenAI endpoint
    return OpenAIChatModel(
        settings.llm_model,
        provider=OpenAIProvider(
            base_url=base_url,
            api_key=settings.llm_api_key or ("ollama" if local_mode else ""),
        ),
    )
