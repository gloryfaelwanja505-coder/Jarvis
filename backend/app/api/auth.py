import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from threading import Lock
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr
from starlette.requests import HTTPConnection

from app.config import Settings

router = APIRouter()
SESSION_COOKIE = "jarvis_session"
SESSION_SECONDS = 8 * 60 * 60
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_ATTEMPT_LIMIT = 5


class LoginRequest(BaseModel):
    password: SecretStr = Field(min_length=12, max_length=256)


class LoginRateLimiter:
    def __init__(self) -> None:
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, identity: str) -> bool:
        now = time.monotonic()
        with self._lock:
            attempts = self._attempts[identity]
            while attempts and now - attempts[0] >= LOGIN_WINDOW_SECONDS:
                attempts.popleft()
            return len(attempts) < LOGIN_ATTEMPT_LIMIT

    def record_failure(self, identity: str) -> None:
        with self._lock:
            self._attempts[identity].append(time.monotonic())

    def clear(self, identity: str) -> None:
        with self._lock:
            self._attempts.pop(identity, None)


def _session_signature(secret: str, payload: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def issue_session(request: Request) -> str:
    settings: Settings = request.app.state.settings
    secret = settings.auth_password.get_secret_value()
    expires_at = int(time.time()) + SESSION_SECONDS
    nonce = secrets.token_urlsafe(32)
    payload = f"{nonce}.{expires_at}"
    request.app.state.active_sessions[nonce] = expires_at
    return f"{payload}.{_session_signature(secret, payload)}"


def session_nonce(request: HTTPConnection) -> str | None:
    settings: Settings = request.app.state.settings
    if not settings.auth_configured:
        return None
    token = request.cookies.get(SESSION_COOKIE, "")
    try:
        nonce, expires, signature = token.rsplit(".", 2)
        expires_at = int(expires)
    except (ValueError, TypeError):
        return None
    payload = f"{nonce}.{expires}"
    expected = _session_signature(settings.auth_password.get_secret_value(), payload)
    if (
        expires_at <= int(time.time())
        or not hmac.compare_digest(expected, signature)
        or request.app.state.active_sessions.get(nonce) != expires_at
    ):
        return None
    return nonce


def has_authenticated_session(request: HTTPConnection) -> bool:
    return session_nonce(request) is not None


def _normalized_origin(value: str) -> tuple[str, str, int | None] | None:
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            return None
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if port == (443 if scheme == "https" else 80):
        port = None
    return scheme, parsed.hostname.lower(), port


def trusted_request_origin(request: HTTPConnection, allowed_origins: list[str]) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return True
    request_scheme = {"ws": "http", "wss": "https"}.get(request.url.scheme, request.url.scheme)
    request_origin = _normalized_origin(f"{request_scheme}://{request.url.netloc}")
    origin_value = _normalized_origin(origin)
    allowed = {_normalized_origin(item) for item in allowed_origins}
    allowed.discard(None)
    return origin_value is not None and (
        origin_value == request_origin or origin_value in allowed
    )


def trusted_websocket_origin(request: HTTPConnection) -> bool:
    settings: Settings = request.app.state.settings
    return trusted_request_origin(request, settings.cors_origins)


@router.get("/auth/session")
def get_session(request: Request) -> dict[str, bool]:
    return {
        "configured": request.app.state.settings.auth_configured,
        "authenticated": has_authenticated_session(request),
    }


@router.post("/auth/login")
def login(payload: LoginRequest, request: Request, response: Response) -> dict[str, bool]:
    settings: Settings = request.app.state.settings
    if not settings.auth_configured:
        raise HTTPException(
            status_code=503,
            detail="Set JARVIS_AUTH_PASSWORD to a strong password of at least 12 characters.",
        )
    identity = request.client.host if request.client else "unknown"
    limiter: LoginRateLimiter = request.app.state.login_rate_limiter
    if not limiter.allow(identity):
        raise HTTPException(status_code=429, detail="Too many login attempts. Try again later.")
    expected = settings.auth_password.get_secret_value()
    supplied = payload.password.get_secret_value()
    if not hmac.compare_digest(expected, supplied):
        limiter.record_failure(identity)
        raise HTTPException(status_code=401, detail="The password is incorrect.")
    limiter.clear(identity)
    response.set_cookie(
        SESSION_COOKIE,
        issue_session(request),
        max_age=SESSION_SECONDS,
        httponly=True,
        secure=settings.require_https,
        samesite="strict",
        path="/",
    )
    return {"authenticated": True}


@router.post("/auth/logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    nonce = session_nonce(request)
    if nonce:
        request.app.state.active_sessions.pop(nonce, None)
    response.delete_cookie(
        SESSION_COOKIE,
        httponly=True,
        secure=request.app.state.settings.require_https,
        samesite="strict",
        path="/",
    )
    return {"authenticated": False}
