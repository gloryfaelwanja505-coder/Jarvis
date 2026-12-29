import pytest

from app.config import Settings


def test_openai_key_uses_standard_environment_variable(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    settings = Settings(_env_file=None)

    assert settings.openai_api_key is not None
    assert settings.openai_api_key.get_secret_value() == "test-key"


def test_local_ollama_is_the_default_chat_provider() -> None:
    settings = Settings(_env_file=None)

    assert settings.ai_provider == "ollama"
    assert settings.ollama_model == "llama3.2:1b"
    assert settings.local_only is True
    assert settings.ai_fallback_enabled is False


def test_local_only_rejects_cloud_fallback() -> None:
    with pytest.raises(ValueError, match="Cloud fallback cannot be enabled"):
        Settings(_env_file=None, local_only=True, ai_fallback_enabled=True)


def test_local_only_rejects_cloud_provider_selection() -> None:
    with pytest.raises(ValueError, match="JARVIS_AI_PROVIDER=ollama"):
        Settings(_env_file=None, local_only=True, ai_provider="openai")


def test_deepseek_settings_use_standard_environment_variables(monkeypatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-deepseek-key")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-reasoner")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.test")

    settings = Settings(_env_file=None)

    assert settings.deepseek_api_key is not None
    assert settings.deepseek_api_key.get_secret_value() == "test-deepseek-key"
    assert settings.deepseek_model == "deepseek-reasoner"
    assert settings.deepseek_base_url == "https://api.deepseek.test"


def test_claude_settings_use_anthropic_environment_variables(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
    monkeypatch.setenv("CLAUDE_MODEL", "claude-test")

    settings = Settings(_env_file=None)

    assert settings.claude_api_key is not None
    assert settings.claude_api_key.get_secret_value() == "test-anthropic-key"
    assert settings.claude_model == "claude-test"
