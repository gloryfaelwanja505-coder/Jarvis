from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from app.ai.ai_manager import AIManager
from app.ai.context_manager import ContextManager
from app.api.assistant import router as assistant_router
from app.api.auth import (
    LoginRateLimiter,
    has_authenticated_session,
    router as auth_router,
    trusted_request_origin,
    trusted_websocket_origin,
)
from app.api.calling import router as calling_router
from app.api.calling_webhooks import router as calling_webhooks_router
from app.api.system import router as system_router
from app.api.voice import router as voice_router
from app.api.routes.chat import recover_interrupted_tasks, router as chat_router
from app.calling.call_manager import CallManager
from app.calling.call_routing import CallRouter
from app.calling.call_sessions import CallConnectionHub
from app.calling.conversation_engine import ConversationEngine
from app.calling.providers.telephone import TwilioTelephoneProvider
from app.calling.providers.webrtc import WebRTCVoiceProvider
from app.calling.scheduler import CallScheduler, ensure_calling_defaults
from app.config import AI_PROVIDER_MODEL_FIELDS, Settings, get_settings
from app.database.base import Base
from app.database.migrations import upgrade_calling_schema
from app.database.session import create_database_engine, create_session_factory
from app.models import AssistantProfile, PasskeyCredential
from app.models.conversation import Conversation, Message
from app.voice.audio_manager import AudioManager
from app.voice.text_to_speech import TextToSpeech
from app.voice.voice_pipeline import VoicePipeline

logger = logging.getLogger(__name__)


def restore_assistant_profile(db: Session, settings: Settings, ai_manager: AIManager) -> None:
    profile = db.get(AssistantProfile, 1)
    if profile is None:
        models = {
            provider: getattr(settings, field)
            for provider, field in AI_PROVIDER_MODEL_FIELDS.items()
        }
        selected_provider = "ollama" if settings.local_only else settings.effective_ai_provider
        settings.default_ai_provider = selected_provider
        active_provider = selected_provider if selected_provider != "auto" else "ollama"
        profile = AssistantProfile(
            id=1,
            selected_provider=selected_provider,
            selected_model=models[active_provider],
            provider_models=models,
            personality=ai_manager.personality,
        )
        db.add(profile)
    else:
        models = dict(profile.provider_models or {})
        models.setdefault("ollama", profile.selected_model)
        for provider, field in AI_PROVIDER_MODEL_FIELDS.items():
            model = models.get(provider)
            if isinstance(model, str) and model.strip():
                setattr(settings, field, model)
            else:
                models[provider] = getattr(settings, field)

        selected_provider = (
            profile.selected_provider or settings.effective_ai_provider
        ).lower().strip()
        if selected_provider not in {"auto", *AI_PROVIDER_MODEL_FIELDS}:
            raise ValueError("The persisted AI provider selection is invalid.")
        if settings.local_only:
            selected_provider = "ollama"
        settings.default_ai_provider = selected_provider
        active_provider = selected_provider if selected_provider != "auto" else "ollama"
        profile.selected_provider = selected_provider
        profile.provider_models = models
        profile.selected_model = models[active_provider]
        ai_manager.personality = profile.personality
        db.add(profile)


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    engine = create_database_engine(app_settings.resolved_database_url())
    session_factory = create_session_factory(engine)
    hub = CallConnectionHub()
    ai_manager = AIManager(app_settings)
    webrtc = WebRTCVoiceProvider(app_settings, session_factory, ai_manager)
    telephone = TwilioTelephoneProvider(app_settings, ai_manager)
    ai_context = ContextManager()
    audio_manager = AudioManager(app_settings)
    voice_pipeline = VoicePipeline(audio_manager)
    text_to_speech = TextToSpeech(app_settings)
    conversation_engine = ConversationEngine(app_settings, ai_manager)
    call_router = CallRouter(app_settings, session_factory, hub, webrtc, telephone, conversation_engine)
    call_manager = CallManager(app_settings, session_factory, hub, call_router)
    webrtc.on_connected = call_manager.mark_connected
    webrtc.on_disconnected = call_manager.mark_disconnected
    scheduler = CallScheduler(session_factory, call_manager)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        database_ready = False
        try:
            Base.metadata.create_all(
                bind=engine,
                tables=[
                    Conversation.__table__,
                    Message.__table__,
                    PasskeyCredential.__table__,
                ],
            )
            upgrade_calling_schema(app_settings.resolved_database_url())
            database_ready = True
            with session_factory.begin() as db:
                restore_assistant_profile(db, app_settings, ai_manager)
            ensure_calling_defaults(session_factory, app_settings.default_timezone)
            recover_interrupted_tasks(session_factory)
            await scheduler.start()
            app.state.ready = True
            yield
        finally:
            app.state.ready = False
            await scheduler.shutdown()
            if database_ready:
                recover_interrupted_tasks(
                    session_factory,
                    "JARVIS shut down before this response was saved. No action was replayed.",
                )
            await webrtc.close_all()
            await hub.close()
            await conversation_engine.close()
            engine.dispose()

    app = FastAPI(title="JARVIS API", version="0.1.0", lifespan=lifespan)
    app.state.settings = app_settings
    app.state.session_factory = session_factory
    app.state.ai_manager = ai_manager
    app.state.ai_context = ai_context
    app.state.audio_manager = audio_manager
    app.state.voice_pipeline = voice_pipeline
    app.state.text_to_speech = text_to_speech
    app.state.calling_hub = hub
    app.state.calling_webrtc = webrtc
    app.state.calling_telephone = telephone
    app.state.calling_manager = call_manager
    app.state.calling_scheduler = scheduler
    app.state.calling_conversation_engine = conversation_engine
    from app.calling.security import CallingRateLimiter

    app.state.calling_rate_limiter = CallingRateLimiter()
    app.state.login_rate_limiter = LoginRateLimiter()
    app.state.active_sessions = {}
    app.state.passkey_challenges = {}
    app.state.private_api_rate_limiter = CallingRateLimiter(limit=120, window_seconds=60)
    app.state.ready = False

    @app.middleware("http")
    async def protect_private_api(request: Request, call_next):
        path = request.url.path
        public_paths = {
            "/api/health",
            "/api/ready",
            "/api/auth/session",
            "/api/auth/login",
            "/api/auth/logout",
            "/api/auth/passkey/authenticate/options",
            "/api/auth/passkey/authenticate/verify",
        }
        is_webhook = path.startswith("/api/calling/webhooks/")
        is_private = path.startswith("/api/") and path not in public_paths and not is_webhook
        is_write = request.method not in {"GET", "HEAD", "OPTIONS"}
        requires_csrf_check = is_write and (
            is_private or path in {"/api/auth/login", "/api/auth/logout"}
        )
        if requires_csrf_check:
            if request.headers.get("x-jarvis-request") != "1":
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Missing required request verification header."},
                )
            origin = request.headers.get("origin")
            if origin and not trusted_request_origin(request, app_settings.cors_origins):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Untrusted request origin."},
                )
        if is_private:
            if not has_authenticated_session(request):
                status_code = 503 if not app_settings.auth_configured else 401
                detail = (
                    "Configure JARVIS_AUTH_PASSWORD before using private APIs."
                    if status_code == 503
                    else "Authentication is required."
                )
                return JSONResponse(status_code=status_code, content={"detail": detail})
            peer = request.client.host if request.client else "unknown"
            if not app.state.private_api_rate_limiter.allow(peer):
                return JSONResponse(
                    status_code=429,
                    content={"detail": "API request rate limit exceeded."},
                )
        response = await call_next(request)
        if is_private:
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        return response

    app.include_router(auth_router, prefix="/api")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-Calling-Token", "X-Jarvis-Request"],
    )
    app.include_router(chat_router, prefix="/api")
    app.include_router(assistant_router, prefix="/api")
    app.include_router(voice_router, prefix="/api")
    app.include_router(system_router, prefix="/api")
    app.include_router(calling_router, prefix="/api/calling")
    app.include_router(calling_webhooks_router, prefix="/api/calling/webhooks")

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        selected = await app.state.ai_manager.router.selected_status()
        return {
            "status": "ok",
            "service": "jarvis",
            "ai_configured": selected["configured"],
            "ai_available": selected["available"],
            "ai_provider": selected["provider"],
            "model": selected["model"],
            "calling_auth_configured": app_settings.calling_auth_configured,
            "scheduler_running": scheduler.running,
            "auth_configured": app_settings.auth_configured,
            "local_only": app_settings.local_only,
        }

    @app.get("/api/ready")
    def readiness() -> JSONResponse:
        if not app.state.ready:
            return JSONResponse(status_code=503, content={"status": "not_ready"})
        return JSONResponse(status_code=200, content={"status": "ready"})

    frontend_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if frontend_dist.is_dir():
        app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="frontend")

    return app


app = create_app()
