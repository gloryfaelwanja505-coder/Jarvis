from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from pydantic import SecretStr


def test_private_api_requires_authentication_and_logout_revokes_session(client, monkeypatch) -> None:
    monkeypatch.setattr(
        client.app.state.ai_manager.router,
        "selected_status",
        AsyncMock(
            return_value={
                "provider": "openai",
                "configured": True,
                "available": True,
                "model": "gpt-4.1-mini",
            }
        ),
    )
    assert client.get("/api/memory").status_code == 200
    client.cookies.clear()

    assert client.get("/api/memory").status_code == 401
    assert client.get("/api/system/metrics").status_code == 401
    assert client.get("/api/conversations").status_code == 401
    assert client.get("/api/health").status_code == 200

    login = client.post("/api/auth/login", json={"password": "test-password-for-jarvis"})
    assert login.status_code == 200
    assert client.get("/api/memory").status_code == 200
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/memory").status_code == 401


def test_same_origin_is_trusted_for_login(client) -> None:
    response = client.post(
        "/api/auth/login",
        headers={"Origin": "http://testserver"},
        json={"password": "test-password-for-jarvis"},
    )

    assert response.status_code == 200


def test_private_mutations_require_request_verification_header(client) -> None:
    without_header = client.post(
        "/api/memory",
        headers={"X-Jarvis-Request": ""},
        json={"key": "tea", "value": "peppermint", "approved": True},
    )
    assert without_header.status_code == 403

    with_header = client.post(
        "/api/memory",
        headers={"X-Jarvis-Request": "1"},
        json={"key": "tea", "value": "peppermint", "approved": True},
    )
    assert with_header.status_code == 201

    untrusted_origin = client.post(
        "/api/memory",
        headers={"X-Jarvis-Request": "1", "Origin": "https://attacker.example"},
        json={"key": "other", "value": "value", "approved": True},
    )
    assert untrusted_origin.status_code == 403


def test_private_api_fails_closed_when_password_is_not_configured(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("JARVIS_AUTH_PASSWORD", raising=False)
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'unconfigured.db'}",
    )
    app = create_app(settings)
    with TestClient(app, headers={"X-Jarvis-Request": "1"}) as client:
        assert client.get("/api/auth/session").json() == {
            "configured": False,
            "authenticated": False,
            "passkey_available": False,
        }
        assert client.get("/api/memory").status_code == 503


def test_login_rate_limits_repeated_failures(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        auth_password=SecretStr("test-password-for-jarvis"),
        database_url=f"sqlite:///{tmp_path / 'auth.db'}",
    )
    app = create_app(settings)
    with TestClient(app, headers={"X-Jarvis-Request": "1"}) as client:
        for _ in range(5):
            assert client.post("/api/auth/login", json={"password": "incorrect-password"}).status_code == 401
        blocked = client.post("/api/auth/login", json={"password": "test-password-for-jarvis"})
        assert blocked.status_code == 429
