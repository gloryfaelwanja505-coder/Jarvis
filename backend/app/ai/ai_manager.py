from collections.abc import AsyncIterator

from app.ai.ollama_client import OllamaClient
from app.ai.personality import DEFAULT_PERSONALITY, system_prompt
from app.ai.provider_manager import ProviderManager
from app.config import Settings
from app.ai.router import AIRouter


class AIManager:
    def __init__(
        self,
        settings: Settings,
        ollama: OllamaClient | None = None,
    ) -> None:
        self.settings = settings
        self.ollama = ollama or OllamaClient(settings)
        self.providers = ProviderManager(settings, self.ollama)
        self.personality = DEFAULT_PERSONALITY
        self.router = AIRouter(settings, self.ollama)

    def _messages(
        self,
        history: list[tuple[str, str]],
        preferences: list[tuple[str, str]],
    ) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": system_prompt(self.personality, preferences)},
            *[{"role": role, "content": content} for role, content in history],
        ]

    async def generate(
        self,
        history: list[tuple[str, str]],
        preferences: list[tuple[str, str]] | None = None,
    ) -> str:
        content, _ = await self.generate_with_instruction(
            self._messages(history, preferences or [])[1:],
            system_prompt(self.personality, preferences or []),
        )
        return content

    async def generate_with_instruction(
        self,
        messages: list[dict[str, str]],
        instruction: str,
        provider: str | None = None,
    ) -> tuple[str, str]:
        return await self.router.generate(messages, instruction, provider)

    async def is_available(self) -> bool:
        return await self.router.is_available()

    async def stream(
        self,
        history: list[tuple[str, str]],
        preferences: list[tuple[str, str]] | None = None,
    ) -> AsyncIterator[str]:
        async for text, _ in self.stream_with_instruction(
            self._messages(history, preferences or [])[1:],
            system_prompt(self.personality, preferences or []),
        ):
            yield text

    async def stream_with_instruction(
        self,
        messages: list[dict[str, str]],
        instruction: str,
        provider: str | None = None,
    ) -> AsyncIterator[tuple[str, str]]:
        async for delta in self.router.stream(messages, instruction, provider):
            yield delta
