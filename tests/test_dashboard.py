from datetime import UTC, datetime
from uuid import uuid4

from core.auth import issue_token
from core.db.models import Task, UserDocument
from fastapi.testclient import TestClient

from tests.fakes import MemorySession
from tests.support import make_app, make_settings


def test_dashboard_reads_tables_and_hides_document_payload() -> None:
    settings = make_settings()
    session = MemorySession()
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    task_id = uuid4()
    session.by_model[Task] = [
        Task(
            id=task_id,
            source="manual",
            external_id="m-1",
            title="Сдать отчёт",
            description="черновик",
            status="todo",
            priority=1,
            deadline=now,
            metadata_={"course": "math"},
            created_at=now,
        )
    ]
    session.by_model[UserDocument] = [
        UserDocument(
            id=uuid4(),
            user_id=uuid4(),
            doc_type="passport",
            encrypted_payload=b"super-secret",
            file_path="vault/passport",
            expires_at=now.date(),
            is_sensitive=True,
            updated_at=now,
        )
    ]
    app = make_app(settings, session=session)
    token = issue_token(settings.jwt_secret, "access", 60)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        tasks = client.get("/api/dashboard/tasks", headers=headers)
        documents = client.get("/api/dashboard/documents", headers=headers)
        whole = client.get("/api/dashboard", headers=headers)
    assert tasks.status_code == 200
    assert tasks.json()[0]["title"] == "Сдать отчёт"
    assert tasks.json()[0]["metadata"] == {"course": "math"}
    assert documents.status_code == 200
    body = documents.json()[0]
    assert body["is_sensitive"] is True
    assert "encrypted_payload" not in body
    assert "super-secret" not in documents.text
    assert whole.status_code == 200
    payload = whole.json()
    assert payload["tasks"][0]["id"] == str(task_id)
    assert payload["accounts"] == []
    assert payload["orders"] == []
