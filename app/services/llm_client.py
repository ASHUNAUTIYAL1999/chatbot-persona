"""Provider-agnostic LLM interface plus concrete implementations.

The rest of the app only depends on ``LLMClient``; to add a provider (OpenAI,
Ollama, ...) implement the two methods and register it in ``build_llm_client``.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from fastapi import Request

from app.config import Settings

logger = logging.getLogger(__name__)

# Chat message shape shared by all providers: {"role": "user"|"assistant", "content": str}
ChatMessage = dict[str, str]

# A system prompt is either plain text, or a list of Anthropic-style text blocks
# so a stable prefix can carry a `cache_control` breakpoint. Providers that don't
# support blocks flatten them back to text.
SystemPrompt = str | list[dict]


def flatten_system(system: SystemPrompt) -> str:
    """Collapse system blocks into the equivalent plain-text prompt."""
    if isinstance(system, str):
        return system
    return "\n\n".join(str(block.get("text", "")) for block in system)


class LLMClient(ABC):
    """Minimal surface the chatbot needs from any LLM provider."""

    @abstractmethod
    def stream(
        self, *, system: SystemPrompt, messages: list[ChatMessage], max_tokens: int = 300
    ) -> AsyncIterator[str]:
        """Yield the reply as text chunks."""

    @abstractmethod
    async def complete(
        self, *, system: SystemPrompt, messages: list[ChatMessage], max_tokens: int = 1024
    ) -> str:
        """Return the full reply as a single string (used for maintenance calls)."""


class AnthropicLLMClient(LLMClient):
    """Claude implementation using the official async Anthropic SDK.

    Passes the system prompt through as blocks when it gets them, so the
    `cache_control` breakpoint on the persona core reaches the API intact.
    """

    # Current-generation models reject sampling params (temperature/top_p/top_k
    # return a 400) — drop temperature for these automatically.
    _NO_SAMPLING_PREFIXES = (
        "claude-opus-5",
        "claude-opus-4-7",
        "claude-opus-4-8",
        "claude-sonnet-5",
        "claude-fable",
        "claude-mythos",
    )

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        temperature: float | None = None,
    ) -> None:
        import anthropic

        self._anthropic = anthropic
        # SDK already retries transient errors (429/5xx/connection) twice.
        self._client = anthropic.AsyncAnthropic(api_key=api_key or None)
        self._model = model
        self._temperature = temperature

    def _sampling_kwargs(self) -> dict:
        if self._temperature is None:
            return {}
        # Bedrock model IDs carry an "anthropic." prefix — strip before checking.
        bare_model = self._model.removeprefix("anthropic.")
        if bare_model.startswith(self._NO_SAMPLING_PREFIXES):
            logger.debug(
                "Model %s does not accept sampling params; omitting temperature",
                self._model,
            )
            return {}
        return {"temperature": self._temperature}

    def _is_transient(self, exc: Exception) -> bool:
        a = self._anthropic
        if isinstance(exc, (a.APIConnectionError, a.RateLimitError)):
            return True
        return isinstance(exc, a.APIStatusError) and exc.status_code >= 500

    async def stream(
        self, *, system: SystemPrompt, messages: list[ChatMessage], max_tokens: int = 300
    ) -> AsyncIterator[str]:
        attempts = 0
        while True:
            yielded = False
            try:
                async with self._client.messages.stream(
                    model=self._model,
                    max_tokens=max_tokens,
                    system=system,
                    messages=messages,
                    **self._sampling_kwargs(),
                ) as stream:
                    async for text in stream.text_stream:
                        yielded = True
                        yield text
                return
            except Exception as exc:  # noqa: BLE001 — classified below
                attempts += 1
                # Retry once, but only if nothing was emitted yet (a retry
                # after partial output would duplicate text).
                if yielded or attempts > 1 or not self._is_transient(exc):
                    raise
                logger.warning("Transient LLM error, retrying once: %s", exc)

    async def complete(
        self, *, system: SystemPrompt, messages: list[ChatMessage], max_tokens: int = 1024
    ) -> str:
        attempts = 0
        while True:
            try:
                response = await self._client.messages.create(
                    model=self._model,
                    max_tokens=max_tokens,
                    system=system,
                    messages=messages,
                    **self._sampling_kwargs(),
                )
                return "".join(
                    block.text for block in response.content if block.type == "text"
                )
            except Exception as exc:  # noqa: BLE001 — classified below
                attempts += 1
                if attempts > 1 or not self._is_transient(exc):
                    raise
                logger.warning("Transient LLM error, retrying once: %s", exc)


class BedrockAnthropicLLMClient(AnthropicLLMClient):
    """Claude on Amazon Bedrock, authenticated with a Bedrock API key.

    Same Messages API surface as the first-party client; model IDs take an
    "anthropic." prefix (added automatically if missing).
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        region: str,
        temperature: float | None = None,
    ) -> None:
        import anthropic

        self._anthropic = anthropic
        # Bedrock API key goes out as `Authorization: Bearer <key>`; the SDK
        # also falls back to the AWS_BEARER_TOKEN_BEDROCK env var.
        self._client = anthropic.AsyncAnthropicBedrockMantle(
            api_key=api_key or None,
            aws_region=region,
        )
        self._model = model if model.startswith("anthropic.") else f"anthropic.{model}"
        self._temperature = temperature


class GroqLLMClient(LLMClient):
    """Groq implementation using the official async Groq SDK.

    Groq speaks the OpenAI chat-completions dialect: the system prompt is a
    leading ``role="system"`` message rather than a separate field, so we
    prepend it to the message list.
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        temperature: float | None = None,
    ) -> None:
        import groq

        self._groq = groq
        # SDK retries transient errors (429/5xx/connection) twice by default.
        self._client = groq.AsyncGroq(api_key=api_key or None)
        self._model = model
        self._temperature = temperature

    def _build_messages(
        self, system: SystemPrompt, messages: list[ChatMessage]
    ) -> list[ChatMessage]:
        out: list[ChatMessage] = []
        text = flatten_system(system)
        if text:
            out.append({"role": "system", "content": text})
        out.extend(messages)
        return out

    def _sampling_kwargs(self) -> dict:
        return {} if self._temperature is None else {"temperature": self._temperature}

    def _is_transient(self, exc: Exception) -> bool:
        g = self._groq
        if isinstance(exc, (g.APIConnectionError, g.RateLimitError)):
            return True
        return isinstance(exc, g.APIStatusError) and exc.status_code >= 500

    async def stream(
        self, *, system: SystemPrompt, messages: list[ChatMessage], max_tokens: int = 300
    ) -> AsyncIterator[str]:
        attempts = 0
        while True:
            yielded = False
            try:
                stream = await self._client.chat.completions.create(
                    model=self._model,
                    max_tokens=max_tokens,
                    messages=self._build_messages(system, messages),
                    stream=True,
                    **self._sampling_kwargs(),
                )
                async for chunk in stream:
                    delta = chunk.choices[0].delta.content if chunk.choices else None
                    if delta:
                        yielded = True
                        yield delta
                return
            except Exception as exc:  # noqa: BLE001 — classified below
                attempts += 1
                # Retry once, but only if nothing was emitted yet (a retry
                # after partial output would duplicate text).
                if yielded or attempts > 1 or not self._is_transient(exc):
                    raise
                logger.warning("Transient LLM error, retrying once: %s", exc)

    async def complete(
        self, *, system: SystemPrompt, messages: list[ChatMessage], max_tokens: int = 1024
    ) -> str:
        attempts = 0
        while True:
            try:
                response = await self._client.chat.completions.create(
                    model=self._model,
                    max_tokens=max_tokens,
                    messages=self._build_messages(system, messages),
                    **self._sampling_kwargs(),
                )
                return response.choices[0].message.content or ""
            except Exception as exc:  # noqa: BLE001 — classified below
                attempts += 1
                if attempts > 1 or not self._is_transient(exc):
                    raise
                logger.warning("Transient LLM error, retrying once: %s", exc)


class MockLLMClient(LLMClient):
    """Offline stand-in: canned replies, no API key needed (dev + tests)."""

    def __init__(
        self,
        stream_chunks: list[str] | None = None,
        complete_response: str = "[]",
    ) -> None:
        self.stream_chunks = stream_chunks or ["hey! ", "(mock reply) ", "what's up?"]
        self.complete_response = complete_response
        self.stream_calls: list[dict] = []
        self.complete_calls: list[dict] = []

    async def stream(
        self, *, system: SystemPrompt, messages: list[ChatMessage], max_tokens: int = 300
    ) -> AsyncIterator[str]:
        self.stream_calls.append(self._record(system, messages, max_tokens))
        for chunk in self.stream_chunks:
            yield chunk

    async def complete(
        self, *, system: SystemPrompt, messages: list[ChatMessage], max_tokens: int = 1024
    ) -> str:
        self.complete_calls.append(self._record(system, messages, max_tokens))
        return self.complete_response

    @staticmethod
    def _record(
        system: SystemPrompt, messages: list[ChatMessage], max_tokens: int
    ) -> dict:
        """`system` is recorded flattened so assertions can just search the text;
        `system_blocks` keeps the original for cache-breakpoint assertions."""
        return {
            "system": flatten_system(system),
            "system_blocks": system,
            "messages": messages,
            "max_tokens": max_tokens,
        }


def build_llm_client(settings: Settings) -> LLMClient:
    if settings.llm_provider == "anthropic":
        return AnthropicLLMClient(
            api_key=settings.llm_api_key,
            model=settings.model_name,
            temperature=settings.llm_temperature,
        )
    if settings.llm_provider == "bedrock":
        return BedrockAnthropicLLMClient(
            api_key=settings.aws_bearer_token_bedrock,
            model=settings.model_name,
            region=settings.aws_region,
            temperature=settings.llm_temperature,
        )
    if settings.llm_provider == "groq":
        return GroqLLMClient(
            api_key=settings.groq_api_key,
            model=settings.model_name,
            temperature=settings.llm_temperature,
        )
    if settings.llm_provider == "mock":
        return MockLLMClient()
    raise ValueError(f"Unknown LLM_PROVIDER: {settings.llm_provider!r}")


def get_llm_client(request: Request) -> LLMClient:
    """FastAPI dependency — resolves the client created in the app lifespan."""
    return request.app.state.llm_client
