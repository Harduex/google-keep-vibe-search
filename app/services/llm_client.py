"""Thin wrapper around LiteLLM for universal LLM provider support."""

from __future__ import annotations

from typing import Any, AsyncGenerator, Dict, List, Optional
from urllib.parse import urlsplit

import litellm

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def is_local_provider(provider: str, api_base: Optional[str]) -> bool:
    """Return True when configuration targets a local loopback model server (L4)."""
    if (provider or "").lower() == "ollama":
        return True
    if not api_base:
        return False
    parsed = urlsplit(api_base)
    host = (parsed.hostname or "").lower()
    return host in LOOPBACK_HOSTS


def validate_provider_endpoint(model: str, api_base: Optional[str], *, local_mode: bool) -> None:
    """Enforce L4 local-mode isolation and L5 non-credential endpoint rules."""
    if api_base:
        parsed = urlsplit(api_base)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError(
                "Provider URL must not embed credentials; supply keys via LLM_API_KEY."
            )
        host = (parsed.hostname or "").lower()
        if local_mode and host not in LOOPBACK_HOSTS:
            raise ValueError("Local mode cannot direct requests to a remote provider endpoint")
    elif local_mode:
        raise ValueError("Local mode requires an explicit loopback api_base endpoint")


class LLMClient:
    """Unified async LLM client powered by LiteLLM.

    Supports Ollama, OpenAI, Anthropic, and any provider LiteLLM handles.
    """

    def __init__(
        self,
        model: str,
        api_base: Optional[str] = None,
        api_key: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 2048,
        local_mode: bool = False,
    ):
        validate_provider_endpoint(model, api_base, local_mode=local_mode)
        self.model = model
        self.api_base = api_base
        self.api_key = api_key
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.local_mode = local_mode

        # Suppress LiteLLM's verbose logging
        litellm.suppress_debug_info = True

    def _base_kwargs(self, **overrides: Any) -> Dict[str, Any]:
        """Build common kwargs for litellm calls."""
        effective_base = overrides.get("api_base", self.api_base)
        effective_model = str(overrides.get("model", self.model))
        validate_provider_endpoint(effective_model, effective_base, local_mode=self.local_mode)

        effective_key = overrides.get("api_key", self.api_key)
        if not self.local_mode and not effective_key:
            raise ValueError("Hosted LLM provider requires LLM_API_KEY to be configured")

        kwargs: Dict[str, Any] = {"model": self.model}
        if self.api_base:
            kwargs["api_base"] = self.api_base
        if self.api_key:
            kwargs["api_key"] = self.api_key
        kwargs["temperature"] = overrides.pop("temperature", self.temperature)
        kwargs["max_tokens"] = overrides.pop("max_tokens", self.max_tokens)
        kwargs.update(overrides)
        if kwargs.get("reasoning_effort") is not None:
            provider = effective_model.split("/", 1)[0].lower() if "/" in effective_model else ""
            if self.local_mode and provider not in {"ollama", "ollama_chat"}:
                allowed = list(kwargs.get("allowed_openai_params") or [])
                if "reasoning_effort" not in allowed:
                    allowed.append("reasoning_effort")
                kwargs["allowed_openai_params"] = allowed
            else:
                kwargs.setdefault("drop_params", True)
        return kwargs

    async def complete(self, messages: List[Dict[str, str]], **kwargs: Any) -> str:
        """Non-streaming completion. Returns the content string."""
        call_kwargs = self._base_kwargs(**kwargs)
        response = await litellm.acompletion(
            messages=messages,
            stream=False,
            **call_kwargs,
        )
        return response.choices[0].message.content

    async def stream(
        self, messages: List[Dict[str, str]], **kwargs: Any
    ) -> AsyncGenerator[str, None]:
        """Streaming completion. Yields content deltas."""
        call_kwargs = self._base_kwargs(**kwargs)
        response = await litellm.acompletion(
            messages=messages,
            stream=True,
            **call_kwargs,
        )
        async for chunk in response:
            choices = chunk.get("choices", [])
            if choices:
                delta = choices[0].get("delta", {})
                content = delta.get("content", "")
                if content:
                    yield content

    async def complete_with_tools(
        self,
        messages: List[Dict[str, str]],
        tools: List[Dict[str, Any]],
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Completion with tool/function calling support.

        Returns the full response dict including any tool_calls.
        """
        call_kwargs = self._base_kwargs(**kwargs)
        response = await litellm.acompletion(
            messages=messages,
            tools=tools,
            stream=False,
            **call_kwargs,
        )
        message = response.choices[0].message
        return {
            "content": message.content or "",
            "tool_calls": getattr(message, "tool_calls", None) or [],
            "role": message.role,
        }
