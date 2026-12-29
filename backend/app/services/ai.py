from collections.abc import AsyncIterator

from app.ai.ai_manager import AIManager
from app.ai.personality import SYSTEM_INSTRUCTIONS
from app.ai.router import ProviderError
from app.config import Settings

AI_REQUEST_TIMEOUT_SECONDS = 90
AIProviderError = ProviderError


def response_input(messages: list[tuple[str, str]]) -> list[dict[str, str]]:
    return [{"role": role, "content": content} for role, content in messages]


def configured_model(settings: Settings) -> str:
    provider = settings.effective_ai_provider
    model_field = {
        "openai": "openai_model",
        "deepseek": "deepseek_model",
        "gemini": "gemini_model",
        "groq": "groq_model",
        "claude": "claude_model",
        "ollama": "ollama_model",
    }.get(provider, "ollama_model")
    return getattr(settings, model_field)


def chat_provider(settings: Settings) -> str:
    return settings.effective_ai_provider


def ai_is_configured(settings: Settings) -> bool:
    return AIManager(settings).router.is_configured(settings.effective_ai_provider)


async def ollama_chat(settings: Settings, messages: list[tuple[str, str]]) -> str:
    content, _ = await AIManager(settings).generate_with_instruction(
        response_input(messages),
        SYSTEM_INSTRUCTIONS,
        provider="ollama",
    )
    return content


async def stream_ollama_chat(
    settings: Settings,
    messages: list[tuple[str, str]],
) -> AsyncIterator[str]:
    async for text, _ in AIManager(settings).stream_with_instruction(
        response_input(messages),
        SYSTEM_INSTRUCTIONS,
        provider="ollama",
    ):
        yield text
