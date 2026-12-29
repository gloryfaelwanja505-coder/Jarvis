import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx

from app.ai.ai_manager import AIManager
from app.ai.gemini import GeminiError
from app.ai.router import AIRouter, ProviderError
from app.config import Settings
from app.services import ai


def install_transport(monkeypatch, handler) -> list[httpx.Request]:
    requests: list[httpx.Request] = []
    async_client = httpx.AsyncClient

    def create_client(*args, **kwargs):
        def capture(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        return async_client(*args, transport=httpx.MockTransport(capture), **kwargs)

    monkeypatch.setattr("app.ai.ollama_client.httpx.AsyncClient", create_client)
    return requests


def test_ollama_chat_uses_configured_model_and_shared_instructions(monkeypatch) -> None:
    requests = install_transport(
        monkeypatch,
        lambda _: httpx.Response(
            200,
            json={
                "message": {"content": "Hello."},
                "prompt_eval_count": 12,
                "eval_count": 4,
            },
        ),
    )
    settings = Settings(
        _env_file=None,
        ai_provider="ollama",
        ollama_base_url="http://ollama.test",
        ollama_model="llama3.2:1b",
    )

    reply = asyncio.run(ai.ollama_chat(settings, [("user", "Hi.")]))

    payload = json.loads(requests[0].content)
    assert reply == "Hello."
    assert requests[0].url == "http://ollama.test/api/chat"
    assert payload["model"] == "llama3.2:1b"
    assert payload["stream"] is False
    assert "Never claim that you performed an external action." in payload["messages"][0]["content"]


def test_ollama_stream_yields_text_deltas_and_records_usage(monkeypatch) -> None:
    body = (
        b'{"message":{"content":"Local "},"done":false}\n'
        b'{"message":{"content":"reply."},"done":true,"prompt_eval_count":8,"eval_count":3}\n'
    )
    requests = install_transport(monkeypatch, lambda _: httpx.Response(200, content=body))
    settings = Settings(_env_file=None, ai_provider="ollama")
    router = AIRouter(settings)

    async def collect() -> list[str]:
        return [part async for part, _ in router.stream([{"role": "user", "content": "Hi."}], "JARVIS")]

    assert asyncio.run(collect()) == ["Local ", "reply."]
    payload = json.loads(requests[0].content)
    assert requests[0].url == "http://127.0.0.1:11434/api/chat"
    assert payload["model"] == "llama3.2:1b"
    assert payload["stream"] is True
    assert router.usage["ollama"].requests == 1
    assert router.usage["ollama"].prompt_tokens == 8
    assert router.usage["ollama"].completion_tokens == 3


def test_ollama_connectivity_verifies_selected_model(monkeypatch) -> None:
    install_transport(
        monkeypatch,
        lambda _: httpx.Response(
            200,
            json={"models": [{"name": "llama3.2:1b"}, {"name": "qwen2.5:1.5b"}]},
        ),
    )
    router = AIRouter(Settings(_env_file=None, ollama_model="qwen2.5:1.5b"))

    health = asyncio.run(router.health("ollama"))

    assert health["state"] == "connected"
    assert health["available"] is True
    assert health["models"] == ["llama3.2:1b", "qwen2.5:1.5b"]


def test_ai_manager_adds_personality_and_approved_preferences() -> None:
    class FakeOllama:
        async def list_models(self):
            return ["llama3.2:1b"]

        async def generate_with_usage(self, messages, model=None):
            return messages[0]["content"], None

        async def stream_events(self, messages, model=None):
            yield messages[0]["content"], None

    manager = AIManager(Settings(_env_file=None), ollama=FakeOllama())
    manager.personality = "Thoughtful and concise."

    async def verify() -> str:
        return await manager.generate([("user", "Remember my tea.")], [("tea", "peppermint")])

    prompt = asyncio.run(verify())
    assert "Thoughtful and concise." in prompt
    assert "tea: peppermint" in prompt
    assert "Never claim that you performed an external action." in prompt


def test_local_only_never_falls_back_to_cloud_when_ollama_fails(monkeypatch) -> None:
    settings = Settings(_env_file=None, local_only=True, ai_fallback_enabled=False)
    router = AIRouter(settings)
    cloud_request = AsyncMock()

    async def fail_local(*_args, **_kwargs):
        raise ProviderError("ollama", "Ollama is unavailable.")

    monkeypatch.setattr(router, "_ollama_generate", fail_local)
    monkeypatch.setattr(router, "_openai_generate", cloud_request)

    async def attempt():
        try:
            await router.generate([], "local instructions")
        except ProviderError:
            return
        raise AssertionError("Expected local-only generation to fail when Ollama is unavailable.")

    asyncio.run(attempt())
    cloud_request.assert_not_awaited()


def test_auto_provider_does_not_use_cloud_when_fallback_is_disabled() -> None:
    settings = Settings(
        _env_file=None,
        local_only=False,
        default_ai_provider="auto",
        ai_fallback_enabled=False,
    )
    assert AIRouter(settings)._order() == ["ollama"]


def test_local_only_status_does_not_probe_cloud_providers(monkeypatch) -> None:
    settings = Settings(_env_file=None, local_only=True)
    router = AIRouter(settings)
    health = AsyncMock(
        side_effect=lambda provider: {
            "provider": provider,
            "configured": False,
            "available": False,
            "model": "local",
        }
    )
    monkeypatch.setattr(router, "health", health)

    status = asyncio.run(router.status())

    assert [call.args[0] for call in health.await_args_list] == ["ollama"]
    assert all(
        item["state"] == "disabled"
        for item in status["providers"]
        if item["provider"] != "ollama"
    )


def test_usage_estimate_is_incremental_and_unknown_cost_stays_unknown() -> None:
    router = AIRouter(
        Settings(
            _env_file=None,
            local_only=False,
            openai_model="gpt-4.1-mini",
            deepseek_model="unpriced-model",
        )
    )
    usage = type("Usage", (), {"input_tokens": 100, "output_tokens": 50})()

    router._record("openai", usage)
    router._record("openai", usage)
    router._record("deepseek", usage)

    assert router.usage["openai"].estimated_cost == 0.00024
    assert router.usage["deepseek"].estimated_cost is None


def test_openai_connectivity_and_generation_use_configured_model(monkeypatch) -> None:
    from app.ai import router as router_module

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.models = SimpleNamespace(
                list=AsyncMock(
                    return_value=SimpleNamespace(data=[SimpleNamespace(id="gpt-4.1-mini")])
                )
            )
            self.responses = SimpleNamespace(
                create=AsyncMock(
                    return_value=SimpleNamespace(
                        output_text="OpenAI reply.",
                        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
                    )
                )
            )

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    created = []
    fake = FakeClient(api_key="placeholder")

    def create_client(**kwargs):
        created.append(kwargs)
        fake.kwargs = kwargs
        return fake

    monkeypatch.setattr(router_module, "AsyncOpenAI", create_client)
    settings = Settings(
        _env_file=None,
        local_only=False,
        default_ai_provider="openai",
        openai_api_key="not-a-real-key",
    )
    router = AIRouter(settings)

    async def verify():
        health = await router.health("openai")
        reply = await router.generate([{"role": "user", "content": "Hi"}], "JARVIS")
        return health, reply

    health, reply = asyncio.run(verify())

    assert health["state"] == "connected"
    assert health["available"] is True
    assert "not-a-real-key" not in json.dumps(health)
    assert reply == ("OpenAI reply.", "gpt-4.1-mini")
    assert created[0]["api_key"] == "not-a-real-key"
    assert router.usage["openai"].requests == 1


def test_gemini_connectivity_and_generation_use_shared_router(monkeypatch) -> None:
    settings = Settings(
        _env_file=None,
        local_only=False,
        default_ai_provider="gemini",
        gemini_api_key="not-a-real-key",
    )
    router = AIRouter(settings)
    router.gemini = SimpleNamespace(
        list_models=AsyncMock(return_value=["gemini-3.8-flash"]),
        generate=AsyncMock(
            return_value=(
                "Gemini reply.",
                SimpleNamespace(prompt_token_count=11, candidates_token_count=6),
            )
        ),
    )

    async def verify():
        health = await router.health("gemini")
        reply = await router.generate([{"role": "user", "content": "Hi"}], "JARVIS")
        return health, reply

    health, reply = asyncio.run(verify())
    assert health["available"] is True
    assert reply == ("Gemini reply.", "gemini-3.8-flash")
    assert router.usage["gemini"].prompt_tokens == 11


def test_claude_connectivity_and_generation_use_messages_api(monkeypatch) -> None:
    requests = install_transport(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json=(
                {
                    "data": [{"id": "claude-sonnet-5-6"}],
                    "has_more": False,
                }
                if request.method == "GET"
                else {
                    "content": [{"type": "text", "text": "Claude reply."}],
                    "usage": {"input_tokens": 12, "output_tokens": 5},
                }
            ),
        ),
    )
    router = AIRouter(
        Settings(
            _env_file=None,
            local_only=False,
            default_ai_provider="claude",
            claude_api_key="test-claude-key",
        )
    )

    async def verify():
        health = await router.health("claude")
        reply = await router.generate(
            [{"role": "user", "content": "Hi"}],
            "JARVIS instructions",
        )
        return health, reply

    health, reply = asyncio.run(verify())

    request_body = json.loads(requests[1].content)
    assert health["available"] is True
    assert "test-claude-key" not in json.dumps(health)
    assert reply == ("Claude reply.", "claude-sonnet-5-6")
    assert requests[0].url.path == "/v1/models"
    assert requests[0].headers["x-api-key"] == "test-claude-key"
    assert request_body["system"] == "JARVIS instructions"
    assert request_body["messages"] == [{"role": "user", "content": "Hi"}]
    assert router.usage["claude"].prompt_tokens == 12
    assert router.usage["claude"].completion_tokens == 5


def test_claude_stream_yields_text_and_records_usage(monkeypatch) -> None:
    body = (
        b'event: message_start\n'
        b'data: {"type":"message_start","message":{"usage":{"input_tokens":9,"output_tokens":0}}}\n\n'
        b'event: content_block_delta\n'
        b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Claude "}}\n\n'
        b'event: content_block_delta\n'
        b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"stream."}}\n\n'
        b'event: message_delta\n'
        b'data: {"type":"message_delta","usage":{"output_tokens":4}}\n\n'
        b'event: message_stop\n'
        b'data: {"type":"message_stop"}\n\n'
    )
    requests = install_transport(monkeypatch, lambda _: httpx.Response(200, content=body))
    router = AIRouter(
        Settings(
            _env_file=None,
            local_only=False,
            default_ai_provider="claude",
            claude_api_key="test-claude-key",
        )
    )

    async def collect() -> list[str]:
        return [
            part
            async for part, _ in router.stream(
                [{"role": "user", "content": "Hi"}],
                "JARVIS instructions",
            )
        ]

    assert asyncio.run(collect()) == ["Claude ", "stream."]
    assert json.loads(requests[0].content)["stream"] is True
    assert router.usage["claude"].requests == 1
    assert router.usage["claude"].prompt_tokens == 9
    assert router.usage["claude"].completion_tokens == 4


def test_provider_test_forces_a_fresh_model_check() -> None:
    router = AIRouter(
        Settings(
            _env_file=None,
            local_only=False,
            default_ai_provider="claude",
            claude_api_key="test-claude-key",
        )
    )
    router.models = AsyncMock(return_value=["claude-sonnet-5-6"])

    async def verify():
        await router.health("claude")
        return await router.test_provider("claude")

    result = asyncio.run(verify())

    assert result["available"] is True
    assert router.models.await_count == 2


def test_provider_test_reports_gemini_authentication_failure() -> None:
    router = AIRouter(
        Settings(
            _env_file=None,
            local_only=False,
            gemini_api_key="test-gemini-key",
        )
    )
    router.gemini.list_models = AsyncMock(
        side_effect=GeminiError("Gemini authentication failed.", status=401)
    )

    result = asyncio.run(router.test_provider("gemini"))

    assert result["state"] == "unavailable"
    assert result["error"] == "Gemini rejected the API credentials."


def test_openai_stream_records_usage_and_closes_on_cancellation(monkeypatch) -> None:
    from app.ai import router as router_module

    class FakeStream:
        def __init__(self):
            self.closed = False

        async def __aiter__(self):
            yield SimpleNamespace(type="response.output_text.delta", delta="Partial")
            await asyncio.Event().wait()

        async def close(self):
            self.closed = True

    class FakeClient:
        def __init__(self, **_kwargs):
            self.models = SimpleNamespace()
            self.responses = SimpleNamespace(create=AsyncMock())
            self.stream = FakeStream()
            self.responses.create.return_value = self.stream

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    fake = FakeClient()
    monkeypatch.setattr(router_module, "AsyncOpenAI", lambda **kwargs: fake)
    settings = Settings(
        _env_file=None,
        local_only=False,
        default_ai_provider="openai",
        openai_api_key="not-a-real-key",
    )
    router = AIRouter(settings)

    async def cancel_after_first_delta():
        stream = router.stream([{"role": "user", "content": "Hi"}], "JARVIS")
        first = await anext(stream)
        await stream.aclose()
        return first

    assert asyncio.run(cancel_after_first_delta()) == ("Partial", "gpt-4.1-mini")
    assert fake.stream.closed


def test_invalid_provider_is_rejected_without_falling_back() -> None:
    router = AIRouter(Settings(_env_file=None))

    async def attempt():
        try:
            await router.generate([], "JARVIS", provider="missing")
        except ProviderError as exc:
            assert "not supported" in str(exc)
            return
        raise AssertionError("Unknown providers must be rejected.")

    asyncio.run(attempt())


def test_openai_request_timeout_is_reported_without_exposing_credentials(monkeypatch) -> None:
    settings = Settings(
        _env_file=None,
        local_only=False,
        default_ai_provider="openai",
        openai_api_key="not-a-real-key",
        ai_request_timeout=0.005,
    )
    router = AIRouter(settings)

    async def delayed(*_args, **_kwargs):
        await asyncio.sleep(1)

    monkeypatch.setattr(router, "_openai_generate", delayed)

    async def attempt():
        try:
            await router.generate([], "JARVIS")
        except ProviderError as exc:
            assert "timed out" in str(exc)
            assert "not-a-real-key" not in str(exc)
            return
        raise AssertionError("Expected the provider request to time out.")

    asyncio.run(attempt())
