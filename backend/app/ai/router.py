import asyncio
import json
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from time import monotonic
from typing import Any

import httpx
from openai import AsyncOpenAI

from app.ai.claude import ClaudeProvider
from app.ai.gemini import GeminiProvider
from app.ai.ollama_client import OllamaClient, OllamaUnavailable
from app.config import AI_PROVIDER_MODEL_FIELDS, Settings

logger = logging.getLogger(__name__)
AI_PROVIDERS = tuple(AI_PROVIDER_MODEL_FIELDS)
_FALLBACK_ORDER = ("ollama", "openai", "deepseek", "gemini", "groq", "claude")
PROVIDER_CHECK_TIMEOUT = 5.0
HEALTH_CACHE_SECONDS = 30.0


class ProviderError(RuntimeError):
    def __init__(self, provider: str, message: str) -> None:
        super().__init__(message)
        self.provider = provider


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    requests: int = 0
    estimated_cost: float | None = 0.0


class AIRouter:
    """Single server-side gateway for configured AI providers."""

    def __init__(self, settings: Settings, ollama: OllamaClient | None = None) -> None:
        self.settings = settings
        self.ollama = ollama or OllamaClient(settings)
        self.usage: dict[str, Usage] = {name: Usage() for name in AI_PROVIDERS}
        self.last_provider: str | None = None
        self.claude = ClaudeProvider(settings)
        self.gemini = GeminiProvider(settings)
        self._health_cache: dict[str, tuple[float, dict[str, object]]] = {}

    def _configured(self, provider: str) -> bool:
        if provider == "ollama":
            return bool(
                self.settings.ollama_base_url.strip()
                and self.settings.ollama_model.strip()
            )
        key = {
            "openai": self.settings.openai_api_key,
            "deepseek": self.settings.deepseek_api_key,
            "gemini": self.settings.gemini_api_key,
            "groq": self.settings.groq_api_key,
            "claude": self.settings.claude_api_key,
        }.get(provider)
        return key is not None and bool(key.get_secret_value().strip())

    def is_configured(self, provider: str) -> bool:
        if provider == "auto":
            return any(self._configured(candidate) for candidate in self.provider_order())
        if provider not in AI_PROVIDERS:
            raise ProviderError("router", "The selected AI provider is not supported.")
        return self._configured(provider)

    def provider_order(self, requested: str | None = None) -> list[str]:
        selected = (requested or self.settings.effective_ai_provider).lower().strip()
        if selected != "auto" and selected not in AI_PROVIDERS:
            raise ProviderError("router", "The selected AI provider is not supported.")
        if self.settings.local_only and selected not in {"ollama", "auto"}:
            raise ProviderError("router", "Cloud providers are disabled while LOCAL_ONLY=true.")
        if selected == "auto":
            if self.settings.ai_fallback_enabled and not self.settings.local_only:
                return list(_FALLBACK_ORDER)
            return ["ollama"]
        order = [selected]
        if self.settings.ai_fallback_enabled and not self.settings.local_only:
            order.extend(provider for provider in _FALLBACK_ORDER if provider not in order)
        return order

    def _order(self, requested: str | None = None) -> list[str]:
        return self.provider_order(requested)

    def model(self, provider: str) -> str:
        field = AI_PROVIDER_MODEL_FIELDS.get(provider)
        if field is None:
            raise ProviderError("router", "The selected AI provider is not supported.")
        return getattr(self.settings, field)

    def _openai_client(self, provider: str, timeout: float | None = None) -> AsyncOpenAI:
        key = {
            "openai": self.settings.openai_api_key,
            "deepseek": self.settings.deepseek_api_key,
            "groq": self.settings.groq_api_key,
        }[provider]
        if key is None or not key.get_secret_value().strip():
            raise ProviderError(provider, f"{provider.title()} credentials are not configured.")
        base_url = {
            "deepseek": self.settings.deepseek_base_url.rstrip("/"),
            "groq": "https://api.groq.com/openai/v1",
        }.get(provider)
        return AsyncOpenAI(
            api_key=key.get_secret_value(),
            base_url=base_url,
            timeout=timeout or self.settings.ai_request_timeout,
            max_retries=0,
        )

    async def models(self, provider: str) -> list[str]:
        if provider not in AI_PROVIDERS:
            raise ProviderError("router", "The selected AI provider is not supported.")
        if not self._configured(provider):
            raise ProviderError(provider, f"{provider.title()} credentials are not configured.")
        try:
            if provider == "ollama":
                return await self.ollama.list_models()
            if provider == "gemini":
                return await self.gemini.list_models(PROVIDER_CHECK_TIMEOUT)
            if provider == "claude":
                return await self.claude.list_models(PROVIDER_CHECK_TIMEOUT)
            client = self._openai_client(provider, PROVIDER_CHECK_TIMEOUT)
            async with client:
                response = await client.models.list()
            return sorted(
                {
                    item.id
                    for item in response.data
                    if isinstance(getattr(item, "id", None), str) and item.id
                }
            )
        except ProviderError:
            raise
        except Exception as exc:
            logger.info("%s model check failed (%s)", provider, type(exc).__name__)
            status = getattr(exc, "status_code", None)
            if status is None:
                status = getattr(exc, "status", None)
            if status is None and isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
            raise ProviderError(
                provider,
                self._status_error(provider, status)
                or f"{provider.title()} could not verify model availability.",
            ) from exc

    async def health(self, provider: str, *, force: bool = False) -> dict[str, object]:
        model = self.model(provider)
        cached = self._health_cache.get(provider)
        if (
            not force
            and cached is not None
            and cached[1]["model"] == model
            and monotonic() - cached[0] < HEALTH_CACHE_SECONDS
        ):
            return dict(cached[1])
        if not self._configured(provider):
            result = {
                "provider": provider,
                "state": "not_configured",
                "configured": False,
                "available": False,
                "model": model,
                "models": [],
            }
        else:
            try:
                models = await self.models(provider)
                available = self._model_available(provider, model, models)
                result = {
                    "provider": provider,
                    "state": "connected" if available else "model_unavailable",
                    "configured": True,
                    "available": available,
                    "model": model,
                    "models": models,
                }
            except Exception as exc:
                logger.info("%s health check failed (%s)", provider, type(exc).__name__)
                result = {
                    "provider": provider,
                    "state": "unavailable",
                    "configured": True,
                    "available": False,
                    "model": model,
                    "models": [],
                    "error": self._safe_error(provider, exc),
                }
        self._health_cache[provider] = (monotonic(), result)
        return dict(result)

    async def test_provider(self, provider: str) -> dict[str, object]:
        return await self.health(provider, force=True)

    @staticmethod
    def _model_available(provider: str, model: str, models: list[str]) -> bool:
        if model in models:
            return True
        if provider == "ollama" and ":" not in model.rsplit("/", 1)[-1]:
            return f"{model}:latest" in models
        return False

    async def is_available(self) -> bool:
        result = await self.selected_status()
        return bool(result["available"])

    async def selected_status(self) -> dict[str, object]:
        ordered = self.provider_order()
        statuses = await asyncio.gather(*(self.health(provider) for provider in ordered))
        return next((item for item in statuses if item["available"]), statuses[0])

    async def _openai_generate(
        self,
        messages: list[dict[str, str]],
        instruction: str,
    ) -> Any:
        client = self._openai_client("openai")
        async with client:
            return await client.responses.create(
                model=self.settings.openai_model,
                instructions=instruction,
                input=messages,
                stream=False,
            )

    async def _compatible_generate(
        self,
        provider: str,
        messages: list[dict[str, str]],
        instruction: str,
    ) -> Any:
        client = self._openai_client(provider)
        async with client:
            return await client.chat.completions.create(
                model=self.model(provider),
                messages=[{"role": "system", "content": instruction}, *messages],
                temperature=0.7,
                stream=False,
            )

    async def _gemini_generate(
        self,
        messages: list[dict[str, str]],
        instruction: str,
    ) -> tuple[str, Any]:
        return await self.gemini.generate(messages, instruction)

    async def _ollama_generate(
        self,
        messages: list[dict[str, str]],
        instruction: str,
        stream: bool,
    ) -> Any:
        full_messages = [{"role": "system", "content": instruction}, *messages]
        if stream:
            return self.ollama.stream_events(full_messages, self.settings.ollama_model)
        return await self.ollama.generate_with_usage(full_messages, self.settings.ollama_model)

    async def generate(
        self,
        messages: list[dict[str, str]],
        instruction: str,
        provider: str | None = None,
    ) -> tuple[str, str]:
        last_error: Exception | None = None
        for candidate in self._order(provider):
            if not self._configured(candidate):
                last_error = ProviderError(
                    candidate,
                    f"{candidate.title()} credentials are not configured.",
                )
                continue
            for attempt in range(2):
                try:
                    async with asyncio.timeout(self.settings.ai_request_timeout):
                        if candidate == "openai":
                            response = await self._openai_generate(messages, instruction)
                            content = response.output_text
                            usage = getattr(response, "usage", None)
                        elif candidate in {"deepseek", "groq"}:
                            response = await self._compatible_generate(
                                candidate, messages, instruction
                            )
                            content = response.choices[0].message.content
                            usage = getattr(response, "usage", None)
                        elif candidate == "gemini":
                            content, usage = await self._gemini_generate(messages, instruction)
                        elif candidate == "claude":
                            content, usage = await self.claude.generate(messages, instruction)
                        else:
                            content, usage = await self._ollama_generate(
                                messages, instruction, False
                            )
                    if not isinstance(content, str) or not content.strip():
                        raise ProviderError(candidate, "The provider returned an empty response.")
                    self._record(candidate, usage)
                    self.last_provider = candidate
                    return content.strip(), self.model(candidate)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    last_error = exc
                    if attempt == 0 and self._retryable(exc):
                        await asyncio.sleep(0.25)
                        continue
                    logger.warning("%s request failed", candidate)
                    break
        raise ProviderError(
            "router",
            self._safe_error("router", last_error)
            if last_error is not None
            else "No configured AI provider could complete the request.",
        ) from last_error

    async def stream(
        self,
        messages: list[dict[str, str]],
        instruction: str,
        provider: str | None = None,
    ) -> AsyncIterator[tuple[str, str]]:
        last_error: Exception | None = None
        emitted = False
        for candidate in self._order(provider):
            if not self._configured(candidate):
                last_error = ProviderError(
                    candidate,
                    f"{candidate.title()} credentials are not configured.",
                )
                continue
            try:
                async with asyncio.timeout(self.settings.ai_request_timeout):
                    usage = None
                    candidate_emitted = False
                    if candidate == "openai":
                        client = self._openai_client(candidate)
                        async with client:
                            response = await client.responses.create(
                                model=self.settings.openai_model,
                                instructions=instruction,
                                input=messages,
                                stream=True,
                            )
                            try:
                                async for event in response:
                                    if event.type == "response.output_text.delta" and event.delta:
                                        candidate_emitted = True
                                        emitted = True
                                        self.last_provider = candidate
                                        yield event.delta, self.model(candidate)
                                    elif event.type == "response.completed":
                                        usage = getattr(event.response, "usage", None)
                            finally:
                                close = getattr(response, "close", None)
                                if callable(close):
                                    await close()
                    elif candidate in {"deepseek", "groq"}:
                        client = self._openai_client(candidate)
                        async with client:
                            response = await client.chat.completions.create(
                                model=self.model(candidate),
                                messages=[
                                    {"role": "system", "content": instruction},
                                    *messages,
                                ],
                                temperature=0.7,
                                stream=True,
                                stream_options={"include_usage": True},
                            )
                            try:
                                async for chunk in response:
                                    choices = getattr(chunk, "choices", None) or []
                                    text = (
                                        getattr(choices[0].delta, "content", None)
                                        if choices
                                        else None
                                    )
                                    if text:
                                        candidate_emitted = True
                                        emitted = True
                                        self.last_provider = candidate
                                        yield text, self.model(candidate)
                                    usage = getattr(chunk, "usage", None) or usage
                            finally:
                                close = getattr(response, "close", None)
                                if callable(close):
                                    await close()
                    elif candidate == "gemini":
                        events = self.gemini.stream_events(messages, instruction)
                        try:
                            async for text, chunk_usage in events:
                                usage = chunk_usage or usage
                                if text:
                                    candidate_emitted = True
                                    emitted = True
                                    self.last_provider = candidate
                                    yield text, self.model(candidate)
                        finally:
                            await events.aclose()
                    elif candidate == "claude":
                        events = self.claude.stream_events(messages, instruction)
                        try:
                            async for text, chunk_usage in events:
                                usage = chunk_usage or usage
                                if text:
                                    candidate_emitted = True
                                    emitted = True
                                    self.last_provider = candidate
                                    yield text, self.model(candidate)
                        finally:
                            await events.aclose()
                    else:
                        stream_events = await self._ollama_generate(
                            messages, instruction, True
                        )
                        try:
                            async for text, chunk_usage in stream_events:
                                usage = chunk_usage or usage
                                if text:
                                    candidate_emitted = True
                                    emitted = True
                                    self.last_provider = candidate
                                    yield text, self.model(candidate)
                        finally:
                            await stream_events.aclose()
                    if not candidate_emitted:
                        raise ProviderError(candidate, "The provider returned an empty response.")
                    self._record(candidate, usage)
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = exc
                logger.warning("%s stream failed", candidate)
                if emitted or not self.settings.ai_fallback_enabled:
                    break
        if emitted:
            raise ProviderError(
                "router",
                "The AI provider stream was interrupted before completion.",
            ) from last_error
        raise ProviderError(
            "router",
            self._safe_error("router", last_error)
            if last_error is not None
            else "No configured AI provider could stream a response.",
        ) from last_error

    def _retryable(self, exc: Exception) -> bool:
        return isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, TimeoutError))

    def _record(self, provider: str, usage: Any) -> None:
        item = self.usage[provider]
        item.requests += 1
        if usage is None:
            item.estimated_cost = None
            return
        def usage_value(*names: str) -> int:
            for name in names:
                value = usage.get(name) if isinstance(usage, Mapping) else getattr(usage, name, None)
                if value is not None:
                    return int(value)
            return 0

        prompt_tokens = usage_value("input_tokens", "prompt_token_count", "prompt_eval_count")
        completion_tokens = usage_value(
            "output_tokens", "candidates_token_count", "eval_count"
        )
        item.prompt_tokens += prompt_tokens
        item.completion_tokens += completion_tokens
        pricing = {
            "gpt-4.1-mini": (0.40, 1.60),
            "gemini-2.5-flash": (0.30, 2.50),
        }
        if self.settings.ai_pricing_json:
            try:
                pricing.update(json.loads(self.settings.ai_pricing_json))
            except (TypeError, ValueError, json.JSONDecodeError):
                logger.warning("Ignoring invalid AI_PRICING_JSON.")
        rates = pricing.get(self.model(provider))
        if rates is None:
            item.estimated_cost = None
        elif item.estimated_cost is not None:
            prompt_rate, completion_rate = rates
            item.estimated_cost += (
                prompt_tokens * prompt_rate + completion_tokens * completion_rate
            ) / 1_000_000

    def _safe_error(self, provider: str, exc: Exception | None) -> str:
        if exc is None:
            return "No configured AI provider could complete the request."
        if isinstance(exc, ProviderError):
            return str(exc)
        status = getattr(exc, "status_code", None)
        if status is None:
            status = getattr(exc, "status", None)
        if status is None and isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
        status_message = self._status_error(provider, status)
        if status_message:
            return status_message
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
            return "The selected AI provider timed out."
        if isinstance(exc, OllamaUnavailable):
            return "Ollama could not complete the request."
        return "No configured AI provider could complete the request."

    @staticmethod
    def _status_error(provider: str, status: int | None) -> str | None:
        if status in {401, 403}:
            return f"{provider.title()} rejected the API credentials."
        if status == 429:
            return f"{provider.title()} is rate-limited or out of quota."
        if status == 402:
            return f"{provider.title()} rejected the request because the account balance is insufficient."
        return None

    async def status(self) -> dict[str, object]:
        active_providers = [
            provider
            for provider in AI_PROVIDERS
            if not self.settings.local_only or provider == "ollama"
        ]
        active_status = await asyncio.gather(
            *(self.health(provider) for provider in active_providers)
        )
        status_by_provider = {
            item["provider"]: item for item in active_status
        }
        providers = [
            status_by_provider[provider]
            if provider in status_by_provider
            else {
                "provider": provider,
                "state": "disabled",
                "configured": False,
                "available": False,
                "model": self.model(provider),
                "models": [],
            }
            for provider in AI_PROVIDERS
        ]
        provider_status = {item["provider"]: item for item in providers}
        ordered_status = [
            provider_status[provider]
            for provider in self.provider_order()
            if provider in provider_status
        ]
        selected = next(
            (item for item in ordered_status if item["available"]),
            ordered_status[0] if ordered_status else None,
        )
        return {
            "providers": providers,
            "selected": selected,
            "default_provider": self.settings.effective_ai_provider,
            "local_only": self.settings.local_only,
            "fallback_enabled": self.settings.ai_fallback_enabled,
            "usage": {name: vars(value) for name, value in self.usage.items()},
            "usage_persistent": False,
            "spending_limit_enforced": False,
            "last_provider": self.last_provider,
        }
