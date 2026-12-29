import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.config import Settings


class ClaudeProvider:
    API_URL = "https://api.anthropic.com"
    API_VERSION = "2023-06-01"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _headers(self) -> dict[str, str]:
        key = self.settings.claude_api_key
        if key is None or not key.get_secret_value().strip():
            raise ValueError("Claude API credentials are not configured.")
        return {
            "x-api-key": key.get_secret_value(),
            "anthropic-version": self.API_VERSION,
            "content-type": "application/json",
        }

    async def list_models(self, timeout: float | None = None) -> list[str]:
        models: list[str] = []
        params: dict[str, str | int] = {"limit": 1000, "lifecycle[]": "active"}
        async with httpx.AsyncClient(
            timeout=timeout or self.settings.ai_request_timeout
        ) as client:
            while True:
                response = await client.get(
                    f"{self.API_URL}/v1/models",
                    headers=self._headers(),
                    params=params,
                )
                response.raise_for_status()
                result = response.json()
                models.extend(
                    item["id"]
                    for item in result.get("data", [])
                    if isinstance(item, dict) and isinstance(item.get("id"), str)
                )
                if not result.get("has_more"):
                    return models
                after_id = result.get("last_id")
                if not isinstance(after_id, str) or not after_id:
                    return models
                params["after_id"] = after_id

    def _messages(self, messages: list[dict[str, str]]) -> list[dict[str, str]]:
        return [
            {"role": message["role"], "content": message["content"]}
            for message in messages
            if message.get("role") in {"user", "assistant"}
        ]

    def _request_body(
        self,
        messages: list[dict[str, str]],
        instruction: str,
        stream: bool,
    ) -> dict[str, Any]:
        return {
            "model": self.settings.claude_model,
            "max_tokens": 4096,
            "system": instruction,
            "messages": self._messages(messages),
            "stream": stream,
        }

    async def generate(
        self,
        messages: list[dict[str, str]],
        instruction: str,
    ) -> tuple[str, dict[str, int]]:
        async with httpx.AsyncClient(
            timeout=self.settings.ai_request_timeout
        ) as client:
            response = await client.post(
                f"{self.API_URL}/v1/messages",
                headers=self._headers(),
                json=self._request_body(messages, instruction, stream=False),
            )
        response.raise_for_status()
        result = response.json()
        text = "".join(
            block["text"]
            for block in result.get("content", [])
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )
        return text, result.get("usage", {})

    async def stream_events(
        self,
        messages: list[dict[str, str]],
        instruction: str,
    ) -> AsyncIterator[tuple[str, dict[str, int] | None]]:
        usage: dict[str, int] = {}
        async with httpx.AsyncClient(
            timeout=self.settings.ai_request_timeout
        ) as client:
            async with client.stream(
                "POST",
                f"{self.API_URL}/v1/messages",
                headers=self._headers(),
                json=self._request_body(messages, instruction, stream=True),
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line.removeprefix("data:").strip()
                    if not data or data == "[DONE]":
                        continue
                    event = json.loads(data)
                    event_type = event.get("type")
                    if event_type == "message_start":
                        usage.update(event.get("message", {}).get("usage", {}))
                    elif event_type == "message_delta":
                        usage.update(event.get("usage", {}))
                        yield "", usage
                    elif event_type == "content_block_delta":
                        delta = event.get("delta", {})
                        if delta.get("type") == "text_delta":
                            text = delta.get("text")
                            if isinstance(text, str) and text:
                                yield text, None
                    elif event_type == "error":
                        raise RuntimeError("Claude returned an error during streaming.")
