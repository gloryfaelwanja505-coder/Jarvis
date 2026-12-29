import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for key in (
    "OPENAI_API_KEY",
    "JARVIS_OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "CLAUDE_API_KEY",
    "JARVIS_CLAUDE_API_KEY",
    "GEMINI_API_KEY",
    "JARVIS_GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "JARVIS_DEEPSEEK_API_KEY",
    "JARVIS_GROQ_API_KEY",
    "LOCAL_ONLY",
    "JARVIS_LOCAL_ONLY",
    "DEFAULT_AI_PROVIDER",
    "JARVIS_AI_PROVIDER",
    "ALLOW_CLOUD_FALLBACK",
    "AI_FALLBACK_ENABLED",
    "JARVIS_AI_FALLBACK_ENABLED",
    "OPENAI_MODEL",
    "JARVIS_OPENAI_MODEL",
    "GEMINI_MODEL",
    "JARVIS_GEMINI_MODEL",
    "CLAUDE_MODEL",
    "ANTHROPIC_MODEL",
    "JARVIS_CLAUDE_MODEL",
    "DEEPSEEK_MODEL",
    "JARVIS_DEEPSEEK_MODEL",
    "JARVIS_GROQ_MODEL",
    "OLLAMA_MODEL",
    "JARVIS_OLLAMA_MODEL",
    "JARVIS_AUTH_PASSWORD",
):
    os.environ.pop(key, None)

from app.config import Settings
from app.main import create_app


@pytest.fixture
def client(tmp_path) -> Iterator[TestClient]:
    settings = Settings(
        openai_api_key=SecretStr("test-key"),
        calling_access_token=SecretStr("test-calling-token-that-is-at-least-32-chars"),
        auth_password=SecretStr("test-password-for-jarvis"),
        ai_provider="openai",
        local_only=False,
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        _env_file=None,
    )
    app = create_app(settings)
    with TestClient(app, headers={"X-Jarvis-Request": "1"}) as test_client:
        login = test_client.post("/api/auth/login", json={"password": "test-password-for-jarvis"})
        assert login.status_code == 200
        yield test_client
