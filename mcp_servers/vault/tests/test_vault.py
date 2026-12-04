from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet

from schemas import DocumentMeta, PortfolioOut, ProfileListResult, ProfileOut
from server import (
    REDACTED,
    DocumentDraft,
    FernetCipher,
    PortfolioDraft,
    ProfileDraft,
    ResumeRead,
    Runtime,
    StoredDocument,
    VectorHit,
    create_document,
    create_portfolio_item,
    embed_text,
    game_mode_active,
    lifespan,
    load_cipher,
    mask_for_log,
    masks_sensitive_logs,
    mcp,
    profile_http_body,
    read_document,
    require_doc_type,
    resume_http_body,
    search_portfolio,
    upsert_profile,
)

USER = UUID("00000000-0000-0000-0000-000000000001")
WHEN = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
PLAIN = b"PLAINTEXT-MARKER"


class FakeRedis:
    def __init__(self, value: str | None) -> None:
        self.value = value
        self.reads = 0

    async def get(self, name: str) -> str | None:
        self.reads += 1
        assert name == "GAME_MODE"
        return self.value


class MemoryProfiles:
    def __init__(self) -> None:
        self.rows: dict[UUID, ProfileOut] = {}
        self.writes = 0

    async def list_all(self) -> list[ProfileOut]:
        return list(self.rows.values())

    async def get_by_user(self, user_id: UUID) -> ProfileOut | None:
        return self.rows.get(user_id)

    async def upsert(self, draft: ProfileDraft) -> ProfileOut:
        self.writes += 1
        current = self.rows.get(draft.user_id)
        row = ProfileOut(
            id=uuid4() if current is None else current.id,
            user_id=draft.user_id,
            full_name=draft.full_name,
            birth_date=draft.birth_date,
            phone=draft.phone,
            email=draft.email,
            telegram_handle=draft.telegram_handle,
            github_url=draft.github_url,
            university=draft.university,
            faculty_and_group=draft.faculty_and_group,
            t_shirt_size=draft.t_shirt_size,
            skills_matrix=draft.skills_matrix,
            updated_at=WHEN,
        )
        self.rows[draft.user_id] = row
        return row

    async def delete_by_user(self, user_id: UUID) -> bool:
        return self.rows.pop(user_id, None) is not None


class MemoryDocuments:
    def __init__(self) -> None:
        self.rows: dict[UUID, StoredDocument] = {}
        self.writes = 0

    async def list_for_user(self, user_id: UUID) -> list[DocumentMeta]:
        return [row.meta for row in self.rows.values() if row.meta.user_id == user_id]

    async def get(self, document_id: UUID) -> StoredDocument | None:
        return self.rows.get(document_id)

    async def insert(self, draft: DocumentDraft) -> DocumentMeta:
        self.writes += 1
        meta = DocumentMeta(
            id=uuid4(),
            user_id=draft.user_id,
            doc_type=draft.doc_type,
            file_path=draft.file_path,
            expires_at=draft.expires_at,
            is_sensitive=draft.is_sensitive,
            updated_at=WHEN,
        )
        self.rows[meta.id] = StoredDocument(meta=meta, ciphertext=draft.ciphertext)
        return meta

    async def update(self, document_id: UUID, draft: DocumentDraft) -> DocumentMeta | None:
        current = self.rows.get(document_id)
        if current is None:
            return None
        meta = DocumentMeta(
            id=document_id,
            user_id=draft.user_id,
            doc_type=draft.doc_type,
            file_path=draft.file_path,
            expires_at=draft.expires_at,
            is_sensitive=draft.is_sensitive,
            updated_at=WHEN,
        )
        self.rows[document_id] = StoredDocument(meta=meta, ciphertext=draft.ciphertext)
        return meta

    async def delete(self, document_id: UUID) -> bool:
        return self.rows.pop(document_id, None) is not None

    async def latest_resume(self) -> StoredDocument | None:
        found = [row for row in self.rows.values() if row.meta.doc_type == "cv_pdf"]
        if not found:
            return None
        found.sort(key=lambda row: row.meta.updated_at, reverse=True)
        return found[0]


class MemoryPortfolio:
    def __init__(self, fail: bool = False) -> None:
        self.rows: dict[UUID, PortfolioOut] = {}
        self.fail = fail
        self.inserts = 0

    async def list_for_user(self, user_id: UUID) -> list[PortfolioOut]:
        return [row for row in self.rows.values() if row.user_id == user_id]

    async def get(self, item_id: UUID) -> PortfolioOut | None:
        return self.rows.get(item_id)

    async def insert(self, draft: PortfolioDraft) -> PortfolioOut:
        self.inserts += 1
        if self.fail:
            msg = "db"
            raise RuntimeError(msg)
        row = PortfolioOut(
            id=draft.id,
            user_id=draft.user_id,
            project_name=draft.project_name,
            role=draft.role,
            description=draft.description,
            tech_stack=draft.tech_stack,
            repo_url=draft.repo_url,
            qdrant_point_id=draft.qdrant_point_id,
        )
        self.rows[draft.id] = row
        return row

    async def update(self, item_id: UUID, draft: PortfolioDraft) -> PortfolioOut | None:
        if item_id not in self.rows:
            return None
        return await self.insert(draft)

    async def delete(self, item_id: UUID) -> bool:
        return self.rows.pop(item_id, None) is not None


class MemoryIndex:
    def __init__(self) -> None:
        self.points: dict[UUID, tuple[list[float], dict[str, str]]] = {}
        self.deleted: list[UUID] = []
        self.searches = 0

    async def upsert(
        self,
        point_id: UUID,
        vector: list[float],
        payload: dict[str, str],
    ) -> None:
        self.points[point_id] = (vector, payload)

    async def delete(self, point_id: UUID) -> None:
        self.deleted.append(point_id)
        self.points.pop(point_id, None)

    async def search(self, vector: list[float], limit: int) -> list[VectorHit]:
        self.searches += 1
        assert limit >= 1
        hits: list[VectorHit] = []
        for point_id, (stored, payload) in self.points.items():
            score = sum(left * right for left, right in zip(vector, stored, strict=True))
            raw = payload.get("portfolio_id", "")
            portfolio_id = UUID(raw) if raw else None
            hits.append(
                VectorHit(
                    point_id=point_id,
                    score=score,
                    portfolio_id=portfolio_id,
                    project_name=payload.get("project_name", ""),
                    role=payload.get("role", ""),
                    description=payload.get("description", ""),
                )
            )
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:limit]


class BoomCipher:
    def encrypt(self, data: bytes) -> bytes:
        msg = "cipher"
        raise RuntimeError(msg)

    def decrypt(self, token: bytes) -> bytes:
        msg = "cipher"
        raise RuntimeError(msg)


def _draft() -> ProfileDraft:
    return ProfileDraft(
        user_id=USER,
        full_name="Иван Секрет",
        birth_date=date(2000, 1, 2),
        phone="+7000",
        email="ivan@example.com",
        telegram_handle="@ivan",
        github_url="https://github.com/ivan",
        university="СамГТУ",
        faculty_and_group="ФИТ-1",
        t_shirt_size="L",
        skills_matrix={"python": "mid"},
    )


def _profile_row() -> ProfileOut:
    draft = _draft()
    return ProfileOut(
        id=uuid4(),
        user_id=draft.user_id,
        full_name=draft.full_name,
        birth_date=draft.birth_date,
        phone=draft.phone,
        email=draft.email,
        telegram_handle=draft.telegram_handle,
        github_url=draft.github_url,
        university=draft.university,
        faculty_and_group=draft.faculty_and_group,
        t_shirt_size=draft.t_shirt_size,
        skills_matrix=draft.skills_matrix,
        updated_at=WHEN,
    )


def test_game_mode_is_active_only_for_one() -> None:
    assert game_mode_active("1") is True
    assert game_mode_active("0") is False
    assert game_mode_active(None) is False


def test_fernet_key_is_not_echoed() -> None:
    bad = "not-a-fernet-key"
    with pytest.raises(RuntimeError, match="not a Fernet key") as caught:
        load_cipher(bad)
    assert bad not in str(caught.value)
    with pytest.raises(RuntimeError, match="is not set"):
        load_cipher("  ")


def test_doc_type_stays_inside_the_column_comment() -> None:
    assert require_doc_type(" cv_pdf ") == "cv_pdf"
    with pytest.raises(RuntimeError, match="doc_type"):
        require_doc_type("resume")


def test_embed_is_stable_and_fixed_width() -> None:
    left = embed_text("Поиск по документам")
    right = embed_text("Поиск по документам")
    assert left == right
    assert len(left) == 64
    assert embed_text("другое описание") != left
    assert embed_text("   ")


def test_mask_hides_profile_and_payload() -> None:
    masked = mask_for_log(
        {
            "full_name": "Иван Секрет",
            "doc_type": "passport",
            "is_sensitive": True,
            "plaintext_base64": "QUJD",
            "nested": {"email": "ivan@example.com"},
        }
    )
    assert isinstance(masked, dict)
    assert masked["full_name"] == REDACTED
    assert masked["doc_type"] == REDACTED
    assert masked["is_sensitive"] is True
    assert masked["plaintext_base64"] == REDACTED
    assert "Иван Секрет" not in str(masked)
    assert "ivan@example.com" not in str(masked)


@pytest.mark.asyncio
async def test_decorator_logs_redacted_plaintext(caplog: pytest.LogCaptureFixture) -> None:
    @masks_sensitive_logs
    async def sample(full_name: str) -> dict[str, Any]:
        return {"full_name": full_name, "plaintext_base64": "QUJDRA", "doc_type": "cv_pdf"}

    with caplog.at_level(logging.INFO, logger="mcp.vault"):
        result = await sample(full_name="Иван Секрет")
    assert result["full_name"] == "Иван Секрет"
    assert "Иван Секрет" not in caplog.text
    assert "QUJDRA" not in caplog.text
    assert REDACTED in caplog.text


@pytest.mark.asyncio
async def test_game_mode_skips_profile_documents_and_index() -> None:
    redis = FakeRedis("1")
    profiles = MemoryProfiles()
    documents = MemoryDocuments()
    index = MemoryIndex()
    saved = await upsert_profile(redis, profiles, _draft())
    assert saved.deferred is True
    assert profiles.writes == 0
    created = await create_document(
        redis,
        documents,
        BoomCipher(),
        PLAIN,
        user_id=USER,
        doc_type="passport",
        file_path="vault/passport",
        expires_at=date(2030, 1, 1),
        is_sensitive=True,
    )
    assert created.deferred is True
    assert documents.writes == 0
    found = await search_portfolio(redis, index, "поиск", 5)
    assert found.deferred is True
    assert found.hits is None
    assert index.searches == 0


@pytest.mark.asyncio
async def test_document_roundtrip_stores_ciphertext() -> None:
    cipher = FernetCipher(Fernet(Fernet.generate_key()))
    documents = MemoryDocuments()
    created = await create_document(
        FakeRedis(None),
        documents,
        cipher,
        PLAIN,
        user_id=USER,
        doc_type="cv_pdf",
        file_path="docs/cv.pdf",
        expires_at=date(2030, 1, 1),
        is_sensitive=True,
    )
    assert created.document is not None
    stored = documents.rows[created.document.id]
    assert stored.ciphertext != PLAIN
    assert cipher.decrypt(stored.ciphertext) == PLAIN
    read = await read_document(FakeRedis("0"), documents, cipher, created.document.id)
    assert read.plaintext_base64 is not None
    assert read.is_sensitive is True
    assert created.document.file_path == "docs/cv.pdf"


@pytest.mark.asyncio
async def test_portfolio_indexes_description_and_rolls_back_the_point() -> None:
    index = MemoryIndex()
    store = MemoryPortfolio()
    item_id = uuid4()
    point_id = uuid4()
    draft = PortfolioDraft(
        id=item_id,
        user_id=USER,
        project_name="Поиск",
        role="автор",
        description="Сделал поиск по документам",
        tech_stack={"lang": "python"},
        repo_url="https://github.com/ivan/search",
        qdrant_point_id=point_id,
    )
    saved = await create_portfolio_item(FakeRedis(None), store, index, draft)
    assert saved.item is not None
    assert saved.item.qdrant_point_id == point_id
    assert index.points[point_id][0] == embed_text(draft.description)
    assert index.points[point_id][1]["description"] == draft.description
    found = await search_portfolio(FakeRedis(None), index, "документам", 5)
    assert found.hits is not None
    assert found.hits[0].portfolio_id == item_id
    failing = MemoryPortfolio(fail=True)
    bad_point = uuid4()
    bad = PortfolioDraft(
        id=uuid4(),
        user_id=USER,
        project_name="Нет",
        role="автор",
        description="не запишется",
        tech_stack={},
        repo_url="https://example.com/no",
        qdrant_point_id=bad_point,
    )
    with pytest.raises(RuntimeError, match="db"):
        await create_portfolio_item(FakeRedis(None), failing, index, bad)
    assert bad_point in index.deleted
    assert bad_point not in index.points


def test_ambiguous_profile_is_not_returned() -> None:
    status, body = profile_http_body(
        ProfileListResult(game_mode=None, deferred=False, profiles=[_profile_row(), _profile_row()])
    )
    assert status == 409
    assert "full_name" not in body
    assert "Иван" not in str(body)


def test_resume_body_carries_bytes_only_in_the_response_field() -> None:
    status, body = resume_http_body(
        ResumeRead(game_mode=None, deferred=False, filename="cv.pdf", content=PLAIN)
    )
    assert status == 200
    assert body["filename"] == "cv.pdf"
    assert body["content_base64"] == "UExBSU5URVhULU1BUktFUg=="


@pytest.mark.asyncio
async def test_lifespan_does_not_query(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://personal_os:secret@postgres:5432/personal_os",
    )
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("QDRANT_URL", "http://qdrant:6333")
    monkeypatch.setenv("VAULT_FERNET_KEY", Fernet.generate_key().decode("ascii"))
    async with lifespan(mcp) as state:
        assert isinstance(state["runtime"], Runtime)


@pytest.mark.asyncio
async def test_tools_are_registered() -> None:
    tools = await mcp.list_tools()
    names = {tool.name for tool in tools}
    assert {
        "list_profiles",
        "upsert_profile",
        "create_document",
        "read_document",
        "create_portfolio",
        "search_portfolio",
    } <= names
