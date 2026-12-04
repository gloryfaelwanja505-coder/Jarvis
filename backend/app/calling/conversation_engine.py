from collections.abc import Sequence

from app.ai.ai_manager import AIManager
from app.ai.router import ProviderError
from app.calling.call_personality import CallContext, call_instructions
from app.config import Settings


class AIProviderUnavailable(RuntimeError):
    pass


class ConversationEngine:
    def __init__(self, settings: Settings, ai_manager: AIManager | None = None) -> None:
        self.settings = settings
        self.ai_manager = ai_manager or AIManager(settings)

    async def close(self) -> None:
        return None

    async def reply(
        self,
        context: CallContext,
        transcript: Sequence[tuple[str, str]],
    ) -> str:
        if not transcript:
            raise ValueError("A conversation turn is required.")
        try:
            content, _ = await self.ai_manager.generate_with_instruction(
                [{"role": role, "content": value} for role, value in transcript],
                call_instructions(context),
            )
        except ProviderError as exc:
            raise AIProviderUnavailable(str(exc)) from exc
        if not content.strip():
            raise AIProviderUnavailable("The AI provider returned an empty response.")
        return content.strip()

    async def is_available(self) -> bool:
        return await self.ai_manager.is_available()

    async def summarize(self, transcript: str) -> str:
        if not transcript.strip():
            return ""
        prompt = (
            "Summarize this personal-assistant call in 2-4 concise sentences. "
            "Include completed tasks, unfinished priorities, and agreed next steps. "
            "Do not invent details.\n\n"
            f"Transcript:\n{transcript[:30_000]}"
        )
        return await self.reply("evening", [("user", prompt)])

