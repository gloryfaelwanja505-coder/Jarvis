from datetime import datetime, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

from app.main import create_app
from fastapi.testclient import TestClient


def test_conversation_survives_app_restart(client) -> None:
    client.app.state.ai_manager.generate_with_instruction = AsyncMock(
        return_value=("Persisted reply.", "gpt-4.1-mini")
    )

    created = client.post("/api/chat", json={"message": "Persist this."}).json()
    conversation_id = created["conversation_id"]
    settings = client.app.state.settings

    restarted_app = create_app(settings.model_copy())
    with TestClient(restarted_app, headers={"X-Jarvis-Request": "1"}) as restarted_client:
        assert restarted_client.post(
            "/api/auth/login",
            json={"password": "test-password-for-jarvis"},
        ).status_code == 200
        response = restarted_client.get(f"/api/conversations/{conversation_id}")
        assert response.status_code == 200
        assert [message["content"] for message in response.json()["messages"]] == [
            "Persist this.",
            "Persisted reply.",
        ]


def test_unfinished_chat_task_is_marked_interrupted_after_restart(client) -> None:
    from app.models import AssistantTask, Message

    client.app.state.ai_manager.generate_with_instruction = AsyncMock(
        return_value=("Saved reply.", "gpt-4.1-mini")
    )
    completed = client.post("/api/chat", json={"message": "Save a task."}).json()
    conversation_id = completed["conversation_id"]
    with client.app.state.session_factory.begin() as db:
        task = db.query(AssistantTask).filter_by(conversation_id=conversation_id).one()
        assistant_message = db.get(Message, task.assistant_message_id)
        task.assistant_message_id = None
        task.status = "running"
        task.stage = "generating"
        task.completed_at = None
        db.delete(assistant_message)

    restarted_app = create_app(client.app.state.settings.model_copy())
    with TestClient(restarted_app, headers={"X-Jarvis-Request": "1"}) as restarted_client:
        assert restarted_client.post(
            "/api/auth/login",
            json={"password": "test-password-for-jarvis"},
        ).status_code == 200
        response = restarted_client.get(f"/api/conversations/{conversation_id}")
        assert response.status_code == 200
        recovered_task = response.json()["tasks"][0]
        assert recovered_task["status"] == "interrupted"
        assert "No action was replayed" in recovered_task["error_message"]
        with restarted_app.state.session_factory() as db:
            recovered = db.query(AssistantTask).filter_by(id=recovered_task["id"]).one()
            assert recovered.stage == "interrupted"


def test_delete_conversation_removes_messages_tasks_and_checkpoints(client) -> None:
    from app.models import AssistantTask, AssistantTaskCheckpoint, Conversation, Message

    client.app.state.ai_manager.generate_with_instruction = AsyncMock(
        return_value=("Delete me.", "gpt-4.1-mini")
    )
    created = client.post("/api/chat", json={"message": "Create this conversation."}).json()
    conversation_id = created["conversation_id"]

    deleted = client.delete(f"/api/conversations/{conversation_id}")

    assert deleted.status_code == 204
    assert client.get(f"/api/conversations/{conversation_id}").status_code == 404
    with client.app.state.session_factory() as db:
        assert db.get(Conversation, conversation_id) is None
        assert db.query(Message).filter_by(conversation_id=conversation_id).count() == 0
        assert db.query(AssistantTask).filter_by(conversation_id=conversation_id).count() == 0
        assert db.query(AssistantTaskCheckpoint).count() == 0


def test_unfinished_call_attempt_is_marked_failed_after_restart(client) -> None:
    from app.models import CallAttempt, CallSession

    call_id = str(uuid4())
    with client.app.state.session_factory.begin() as db:
        db.add(
            CallSession(
                id=call_id,
                status="active",
                started_at=datetime.now(timezone.utc),
            )
        )
        db.add(
            CallAttempt(
                session_id=call_id,
                attempt_number=1,
                channel="webrtc",
                status="in_progress",
            )
        )

    client.app.state.calling_manager.recover_interrupted_sessions()

    with client.app.state.session_factory() as db:
        call = db.get(CallSession, call_id)
        attempt = db.query(CallAttempt).filter_by(session_id=call_id).one()
        assert call.status == "failed"
        assert call.outcome == "backend_restarted"
        assert attempt.status == "failed"
        assert attempt.result == "backend_restarted"
        assert attempt.completed_at is not None
