import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.ollama_client import OllamaUnavailable
from app.actions.drafts import save_draft
from app.api.dependencies import get_db
from app.config import AI_PROVIDER_MODEL_FIELDS
from app.ai.router import ProviderError
from app.models import (
    AssistantAction,
    AssistantActionAudit,
    AssistantMemory,
    AssistantProfile,
)
from app.models.conversation import utc_now
from app.schemas.assistant import (
    ActionDraftCreate,
    ActionDraftResponse,
    AIProviderSelection,
    MemoryCreate,
    MemoryResponse,
    ModelSelection,
    PersonalityUpdate,
)

router = APIRouter()
Db = Annotated[Session, Depends(get_db)]


def persist_provider_settings(db: Session, request: Request) -> None:
    settings = request.app.state.settings
    manager = request.app.state.ai_manager
    models = {
        provider: getattr(settings, field)
        for provider, field in AI_PROVIDER_MODEL_FIELDS.items()
    }
    selected_provider = settings.effective_ai_provider
    active_provider = (
        selected_provider
        if selected_provider in AI_PROVIDER_MODEL_FIELDS
        else manager.router.last_provider or "ollama"
    )
    profile = db.get(AssistantProfile, 1)
    if profile is None:
        profile = AssistantProfile(
            id=1,
            selected_provider=selected_provider,
            selected_model=models[active_provider],
            provider_models=models,
            personality=manager.personality,
        )
        db.add(profile)
    else:
        profile.selected_provider = selected_provider
        profile.selected_model = models[active_provider]
        profile.provider_models = models
        profile.updated_at = utc_now()
    db.commit()


@router.get("/ai/status")
async def ai_status(request: Request) -> dict[str, object]:
    manager = request.app.state.ai_manager
    status = await manager.router.status()
    selected = status["selected"]
    if not isinstance(selected, dict):
        raise HTTPException(status_code=503, detail="No AI provider status is available.")
    return {
        **status,
        "provider": selected["provider"],
        "available": selected["available"],
        "model": selected["model"],
        "models": selected["models"],
        "personality": manager.personality,
    }


@router.get("/ai/providers")
async def ai_providers(request: Request) -> dict[str, object]:
    manager = request.app.state.ai_manager
    if not hasattr(manager, "router"):
        raise HTTPException(status_code=503, detail="AI provider management is unavailable.")
    return await manager.router.status()


@router.post("/ai/providers/{provider}/test")
async def test_ai_provider(provider: str, request: Request) -> dict[str, object]:
    manager = request.app.state.ai_manager
    if provider not in AI_PROVIDER_MODEL_FIELDS:
        raise HTTPException(status_code=404, detail="Unknown AI provider.")
    if request.app.state.settings.local_only and provider != "ollama":
        raise HTTPException(status_code=409, detail="Cloud providers are disabled while LOCAL_ONLY=true.")
    return await manager.router.test_provider(provider)


@router.put("/ai/provider")
def select_ai_provider(
    payload: AIProviderSelection,
    request: Request,
    db: Db,
) -> dict[str, str]:
    provider = payload.provider
    if request.app.state.settings.local_only and provider != "ollama":
        raise HTTPException(
            status_code=409,
            detail="Disable LOCAL_ONLY in backend configuration before selecting a cloud provider.",
        )
    request.app.state.settings.default_ai_provider = provider
    persist_provider_settings(db, request)
    return {"provider": provider}


@router.put("/ai/model")
async def select_ai_model(
    payload: ModelSelection,
    request: Request,
    db: Db,
) -> dict[str, str]:
    manager = request.app.state.ai_manager
    provider = payload.provider or request.app.state.settings.effective_ai_provider
    if provider == "auto":
        provider = manager.router.last_provider or "ollama"
    if request.app.state.settings.local_only and provider != "ollama":
        raise HTTPException(status_code=409, detail="Cloud providers are disabled while LOCAL_ONLY=true.")
    if provider not in AI_PROVIDER_MODEL_FIELDS:
        raise HTTPException(status_code=422, detail="Choose a supported provider before selecting a model.")
    if provider == "ollama":
        try:
            model = await manager.providers.select_local_model(payload.model)
        except OllamaUnavailable as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    else:
        try:
            models = await manager.router.models(provider)
        except ProviderError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if payload.model not in models:
            raise HTTPException(
                status_code=409,
                detail=f"{provider.title()} model is not available: {payload.model}.",
            )
        field = AI_PROVIDER_MODEL_FIELDS[provider]
        setattr(request.app.state.settings, field, payload.model)
        model = payload.model
    persist_provider_settings(db, request)
    return {"model": model, "provider": provider}


@router.put("/ai/personality")
def update_personality(
    payload: PersonalityUpdate,
    request: Request,
    db: Db,
) -> dict[str, str]:
    personality = payload.personality.strip()
    if not personality:
        raise HTTPException(status_code=422, detail="Personality cannot be blank.")
    manager = request.app.state.ai_manager
    profile = db.get(AssistantProfile, 1)
    if profile is None:
        profile = AssistantProfile(
            id=1,
            selected_model=request.app.state.settings.ollama_model,
            personality=personality,
        )
        db.add(profile)
    else:
        profile.personality = personality
        profile.updated_at = utc_now()
    manager.personality = personality
    db.commit()
    return {"personality": personality}


@router.get("/memory", response_model=list[MemoryResponse])
def list_memories(db: Db) -> list[AssistantMemory]:
    return db.scalars(select(AssistantMemory).order_by(AssistantMemory.created_at)).all()


@router.post("/memory", response_model=MemoryResponse, status_code=201)
def save_memory(payload: MemoryCreate, db: Db) -> AssistantMemory:
    if not payload.approved:
        raise HTTPException(status_code=400, detail="A preference must be explicitly approved to save.")
    key = payload.key.strip()
    value = payload.value.strip()
    if not key or not value:
        raise HTTPException(status_code=422, detail="Preference name and value cannot be blank.")
    existing = db.scalar(select(AssistantMemory).where(AssistantMemory.key == key))
    if existing is None:
        memory = AssistantMemory(key=key, value=value, approved=True)
        db.add(memory)
    else:
        existing.value = value
        existing.approved = True
        existing.updated_at = utc_now()
        memory = existing
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="That preference could not be saved.") from exc
    db.refresh(memory)
    return memory


@router.delete("/memory/{memory_id}", status_code=204)
def delete_memory(memory_id: int, db: Db) -> None:
    memory = db.get(AssistantMemory, memory_id)
    if memory is None:
        raise HTTPException(status_code=404, detail="Saved preference not found.")
    db.delete(memory)
    db.commit()


@router.get("/actions", response_model=list[ActionDraftResponse])
def list_action_drafts(db: Db) -> list[AssistantAction]:
    return db.scalars(select(AssistantAction).order_by(AssistantAction.created_at.desc()).limit(50)).all()


@router.post("/actions/drafts", response_model=ActionDraftResponse, status_code=201)
def create_action_draft(payload: ActionDraftCreate, db: Db) -> AssistantAction:
    recipient = payload.recipient.strip()
    if payload.action_type == "email" and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", recipient):
        raise HTTPException(status_code=422, detail="Enter a valid email address for this draft.")
    if payload.action_type == "email" and not (payload.subject or "").strip():
        raise HTTPException(status_code=422, detail="Email drafts need a subject.")
    if not payload.body.strip():
        raise HTTPException(status_code=422, detail="Draft text cannot be blank.")
    return save_draft(db, payload)


@router.post("/actions/{action_id}/approve", response_model=ActionDraftResponse)
def approve_action(action_id: int, db: Db) -> AssistantAction:
    action = db.get(AssistantAction, action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Draft not found.")
    if action.status != "draft":
        raise HTTPException(status_code=409, detail="This draft is no longer awaiting approval.")
    action.status = "approved_not_sent"
    action.updated_at = utc_now()
    db.add(
        AssistantActionAudit(
            action_id=action.id,
            event="approved_not_sent",
            detail="User approved this draft. No authorized delivery adapter is configured; nothing was sent.",
        )
    )
    db.commit()
    db.refresh(action)
    return action
