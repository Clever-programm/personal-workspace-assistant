"""mcp-vault: профиль, документы и портфолио.

Образ копирует только ``server.py`` и ``schemas.py``, поэтому модуль не импортирует ``core/``.
Колонки повторяют ``core/db/models.py``. Своих таблиц нет.

Fernet (``VAULT_FERNET_KEY``) шифрует ``user_documents.encrypted_payload``.
Колонки ``user_profile`` в ERD — дата, JSON и строки, не ``bytea``, поэтому
шифротекст в них не пишется. Расшифровка живёт в памяти вызова. Декоратор
``masks_sensitive_logs`` подменяет чувствительные поля в журнале на ``***REDACTED***``.

Описания проектов индексируются в Qdrant. Имени коллекции, размера вектора и
модели эмбеддингов спека не задаёт: коллекция ``portfolio_items``, вектор —
локальный хеш токенов, без GPU. Перед записью и чтением читается ``GAME_MODE``.
При ``1`` PostgreSQL, Qdrant и Fernet не вызываются.

Строку ``users`` этот сервер не создаёт: в ERD у неё нет атрибутов, ``user_id``
должен уже существовать.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import math
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import wraps
from typing import Any, Protocol
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastmcp import FastMCP
from fastmcp.server.context import Context
from redis.asyncio import Redis
from sqlalchemy import Boolean, Date, DateTime, LargeBinary, String, Text, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from schemas import (
    DeleteResult,
    DocumentListResult,
    DocumentMeta,
    DocumentReadResult,
    DocumentResult,
    GameModeReading,
    PortfolioHit,
    PortfolioListResult,
    PortfolioOut,
    PortfolioResult,
    ProfileListResult,
    ProfileOut,
    ProfileResult,
    SearchResult,
)

logger = logging.getLogger("mcp.vault")

GAME_MODE_KEY = "GAME_MODE"
REDACTED = "***REDACTED***"
COLLECTION = "portfolio_items"
VECTOR_SIZE = 64
DOC_TYPES = frozenset({"passport", "snils", "inn", "student_id", "cv_pdf"})
_ASYNCPG_PREFIX = "postgresql+asyncpg://"
_DEFAULT_REDIS_URL = "redis://redis:6379/0"
_DEFAULT_QDRANT_URL = "http://qdrant:6333"
_SEARCH_CAP = 10
_ALWAYS_MASK = frozenset(
    {
        "full_name",
        "birth_date",
        "phone",
        "email",
        "telegram_handle",
        "github_url",
        "university",
        "faculty_and_group",
        "t_shirt_size",
        "skills_matrix",
        "encrypted_payload",
        "payload_base64",
        "plaintext_base64",
        "content_base64",
        "screenshot_base64",
    }
)
_MASK_PARTS = ("password", "secret", "token", "fernet", "payload")


class RedisReader(Protocol):
    """Минимум клиента Redis с ``decode_responses``: чтение одного ключа."""

    async def get(self, name: str) -> str | None: ...


class Cipher(Protocol):
    def encrypt(self, data: bytes) -> bytes: ...

    def decrypt(self, token: bytes) -> bytes: ...


@dataclass(frozen=True)
class ProfileDraft:
    user_id: UUID
    full_name: str
    birth_date: date
    phone: str
    email: str
    telegram_handle: str
    github_url: str
    university: str
    faculty_and_group: str
    t_shirt_size: str
    skills_matrix: dict[str, Any]


@dataclass(frozen=True)
class DocumentDraft:
    user_id: UUID
    doc_type: str
    ciphertext: bytes
    file_path: str
    expires_at: date
    is_sensitive: bool


@dataclass(frozen=True)
class StoredDocument:
    meta: DocumentMeta
    ciphertext: bytes


@dataclass(frozen=True)
class PortfolioDraft:
    id: UUID
    user_id: UUID
    project_name: str
    role: str
    description: str
    tech_stack: dict[str, Any]
    repo_url: str
    qdrant_point_id: UUID


@dataclass(frozen=True)
class VectorHit:
    point_id: UUID
    score: float
    portfolio_id: UUID | None
    project_name: str
    role: str
    description: str


class ProfileStore(Protocol):
    async def list_all(self) -> list[ProfileOut]: ...

    async def get_by_user(self, user_id: UUID) -> ProfileOut | None: ...

    async def upsert(self, draft: ProfileDraft) -> ProfileOut: ...

    async def delete_by_user(self, user_id: UUID) -> bool: ...


class DocumentStore(Protocol):
    async def list_for_user(self, user_id: UUID) -> list[DocumentMeta]: ...

    async def get(self, document_id: UUID) -> StoredDocument | None: ...

    async def insert(self, draft: DocumentDraft) -> DocumentMeta: ...

    async def update(self, document_id: UUID, draft: DocumentDraft) -> DocumentMeta | None: ...

    async def delete(self, document_id: UUID) -> bool: ...

    async def latest_resume(self) -> StoredDocument | None: ...


class PortfolioStore(Protocol):
    async def list_for_user(self, user_id: UUID) -> list[PortfolioOut]: ...

    async def get(self, item_id: UUID) -> PortfolioOut | None: ...

    async def insert(self, draft: PortfolioDraft) -> PortfolioOut: ...

    async def update(self, item_id: UUID, draft: PortfolioDraft) -> PortfolioOut | None: ...

    async def delete(self, item_id: UUID) -> bool: ...


class VectorIndex(Protocol):
    async def upsert(
        self,
        point_id: UUID,
        vector: list[float],
        payload: dict[str, str],
    ) -> None: ...

    async def delete(self, point_id: UUID) -> None: ...

    async def search(self, vector: list[float], limit: int) -> list[VectorHit]: ...


class Runtime:
    def __init__(
        self,
        redis: RedisReader,
        profiles: ProfileStore,
        documents: DocumentStore,
        portfolio: PortfolioStore,
        index: VectorIndex,
        cipher: Cipher,
    ) -> None:
        self.redis = redis
        self.profiles = profiles
        self.documents = documents
        self.portfolio = portfolio
        self.index = index
        self.cipher = cipher


class _RuntimeBox:
    def __init__(self) -> None:
        self.runtime: Runtime | None = None


_runtime_box = _RuntimeBox()


def game_mode_active(value: str | None) -> bool:
    """Активен только при значении ``1``. ``0`` и отсутствие ключа — обычный режим."""

    return value == "1"


def read_game_mode(value: str | None) -> GameModeReading:
    return GameModeReading(value=value, active=game_mode_active(value))


def require_database_url(database_url: str) -> str:
    url = database_url.strip()
    if not url:
        msg = "DATABASE_URL is not set"
        raise RuntimeError(msg)
    if not url.startswith(_ASYNCPG_PREFIX):
        msg = "DATABASE_URL must use the postgresql+asyncpg driver"
        raise RuntimeError(msg)
    return url


def redis_url_from_env() -> str:
    raw = os.environ.get("REDIS_URL", _DEFAULT_REDIS_URL).strip()
    return raw or _DEFAULT_REDIS_URL


def qdrant_url_from_env() -> str:
    raw = os.environ.get("QDRANT_URL", _DEFAULT_QDRANT_URL).strip()
    return raw or _DEFAULT_QDRANT_URL


def open_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(require_database_url(database_url), pool_pre_ping=True)


def open_redis(url: str) -> Redis:
    return Redis.from_url(url, decode_responses=True)


class AsyncRedisReader:
    """Чтение ключей. ``decode_responses`` включён, наружу уходит только строка."""

    def __init__(self, client: Redis) -> None:
        self._client = client

    async def get(self, name: str) -> str | None:
        value: object = await self._client.get(name)
        if isinstance(value, str) or value is None:
            return value
        return None

    async def aclose(self) -> None:
        await self._client.aclose()


def load_cipher(raw_key: str) -> Fernet:
    """Собирает Fernet. В текст ошибки ключ не подставляется."""

    text = raw_key.strip()
    if not text:
        msg = "VAULT_FERNET_KEY is not set"
        raise RuntimeError(msg)
    try:
        key = text.encode("ascii")
    except UnicodeEncodeError as exc:
        msg = "VAULT_FERNET_KEY is not a Fernet key"
        raise RuntimeError(msg) from exc
    try:
        return Fernet(key)
    except ValueError as exc:
        msg = "VAULT_FERNET_KEY is not a Fernet key"
        raise RuntimeError(msg) from exc


class FernetCipher:
    def __init__(self, fernet: Fernet) -> None:
        self._fernet = fernet

    def encrypt(self, data: bytes) -> bytes:
        return self._fernet.encrypt(data)

    def decrypt(self, token: bytes) -> bytes:
        try:
            plain: bytes = self._fernet.decrypt(token)
        except InvalidToken as exc:
            msg = "Документ не расшифровался"
            raise RuntimeError(msg) from exc
        return plain


def _hidden_key(key: str) -> bool:
    if key in _ALWAYS_MASK:
        return True
    folded = key.casefold()
    return any(part in folded for part in _MASK_PARTS)


def mask_for_log(value: object) -> object:
    """Готовит значение к журналу. Исходный объект не меняется."""

    if hasattr(value, "model_dump"):
        dump = value.model_dump
        if callable(dump):
            return mask_for_log(dump(mode="json"))
    if isinstance(value, dict):
        sensitive = value.get("is_sensitive") is True
        masked: dict[str, object] = {}
        for key, item in value.items():
            key_text = str(key)
            if key_text == "is_sensitive":
                masked[key_text] = item
            elif sensitive or _hidden_key(key_text):
                masked[key_text] = REDACTED
            else:
                masked[key_text] = mask_for_log(item)
        return masked
    if isinstance(value, list | tuple):
        return [mask_for_log(item) for item in value]
    return value


def masks_sensitive_logs[T](
    fn: Callable[..., Awaitable[T]],
) -> Callable[..., Awaitable[T]]:
    """Пишет аргументы и ответ инструмента уже после маскировки."""

    @wraps(fn)
    async def wrapped(*args: object, **kwargs: object) -> T:
        safe = {key: item for key, item in kwargs.items() if key != "ctx"}
        logger.info("tool %s args %s", fn.__name__, mask_for_log(safe))
        result = await fn(*args, **kwargs)
        logger.info("tool %s result %s", fn.__name__, mask_for_log(result))
        return result

    return wrapped


def embed_text(text: str) -> list[float]:
    """Хеш токенов фиксированной длины. Спека модель эмбеддингов не называет."""

    vector = [0.0] * VECTOR_SIZE
    tokens = [part for part in text.casefold().split() if part]
    if not tokens:
        tokens = [" "]
    for token in tokens:
        digest = hashlib.sha256(token.encode()).digest()
        bucket = int.from_bytes(digest[:2], "big") % VECTOR_SIZE
        sign = 1.0 if digest[2] % 2 == 0 else -1.0
        vector[bucket] += sign
    norm = math.sqrt(sum(item * item for item in vector))
    if norm == 0.0:
        return vector
    return [item / norm for item in vector]


def clamp_limit(limit: int) -> int:
    if limit < 1:
        return 1
    if limit > _SEARCH_CAP:
        return _SEARCH_CAP
    return limit


def require_doc_type(raw: str) -> str:
    text = raw.strip()
    if text not in DOC_TYPES:
        msg = "doc_type не из комментария колонки"
        raise RuntimeError(msg)
    return text


def parse_uuid(raw: str, label: str) -> UUID:
    try:
        return UUID(raw)
    except ValueError as exc:
        msg = f"{label} не UUID"
        raise RuntimeError(msg) from exc


def parse_date(raw: str, label: str) -> date:
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        msg = f"{label} не дата"
        raise RuntimeError(msg) from exc


def parse_object(raw: str, label: str) -> dict[str, Any]:
    try:
        loaded: object = json.loads(raw)
    except json.JSONDecodeError as exc:
        msg = f"{label} не JSON"
        raise RuntimeError(msg) from exc
    if not isinstance(loaded, dict):
        msg = f"{label} должен быть объектом"
        raise RuntimeError(msg)
    return {str(key): item for key, item in loaded.items()}


def decode_payload(raw: str) -> bytes:
    try:
        return base64.b64decode(raw, validate=True)
    except binascii.Error as exc:
        msg = "payload_base64 не base64"
        raise RuntimeError(msg) from exc


def resume_filename(file_path: str) -> str:
    name = file_path.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name or "cv.pdf"


def portfolio_payload(
    item_id: UUID,
    project_name: str,
    role: str,
    description: str,
) -> dict[str, str]:
    return {
        "portfolio_id": str(item_id),
        "project_name": project_name,
        "role": role,
        "description": description,
    }


def _as_uuid(value: object, label: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError as exc:
            msg = f"{label} не UUID"
            raise RuntimeError(msg) from exc
    msg = f"{label} не UUID"
    raise RuntimeError(msg)


def _as_date(value: object, label: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    msg = f"{label} не дата"
    raise RuntimeError(msg)


def _as_datetime(value: object, label: str) -> datetime:
    if isinstance(value, datetime):
        return value
    msg = f"{label} не timestamp"
    raise RuntimeError(msg)


def _as_bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, memoryview):
        return value.tobytes()
    msg = "encrypted_payload не bytes"
    raise RuntimeError(msg)


def _as_object(value: object, label: str) -> dict[str, Any]:
    if isinstance(value, dict):
        return {str(key): item for key, item in value.items()}
    msg = f"{label} не объект"
    raise RuntimeError(msg)


def _score(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    return float(value)


def vector_hit(point_id: UUID, score: float, payload: object) -> VectorHit:
    data = payload if isinstance(payload, dict) else {}
    portfolio_raw = data.get("portfolio_id")
    portfolio_id: UUID | None = None
    if isinstance(portfolio_raw, str):
        try:
            portfolio_id = UUID(portfolio_raw)
        except ValueError:
            portfolio_id = None

    def text(key: str) -> str:
        item = data.get(key)
        return item if isinstance(item, str) else ""

    return VectorHit(
        point_id=point_id,
        score=score,
        portfolio_id=portfolio_id,
        project_name=text("project_name"),
        role=text("role"),
        description=text("description"),
    )


async def current_mode(redis: RedisReader) -> GameModeReading:
    return read_game_mode(await redis.get(GAME_MODE_KEY))


async def list_profiles(redis: RedisReader, profiles: ProfileStore) -> ProfileListResult:
    reading = await current_mode(redis)
    if reading.active:
        return ProfileListResult(game_mode=reading.value, deferred=True, profiles=None)
    rows = await profiles.list_all()
    return ProfileListResult(game_mode=reading.value, deferred=False, profiles=rows)


async def get_profile(
    redis: RedisReader,
    profiles: ProfileStore,
    user_id: UUID,
) -> ProfileResult:
    reading = await current_mode(redis)
    if reading.active:
        return ProfileResult(game_mode=reading.value, deferred=True, profile=None)
    row = await profiles.get_by_user(user_id)
    return ProfileResult(game_mode=reading.value, deferred=False, profile=row)


async def upsert_profile(
    redis: RedisReader,
    profiles: ProfileStore,
    draft: ProfileDraft,
) -> ProfileResult:
    reading = await current_mode(redis)
    if reading.active:
        return ProfileResult(game_mode=reading.value, deferred=True, profile=None)
    row = await profiles.upsert(draft)
    return ProfileResult(game_mode=reading.value, deferred=False, profile=row)


async def delete_profile(
    redis: RedisReader,
    profiles: ProfileStore,
    user_id: UUID,
) -> DeleteResult:
    reading = await current_mode(redis)
    if reading.active:
        return DeleteResult(game_mode=reading.value, deferred=True, deleted=None)
    deleted = await profiles.delete_by_user(user_id)
    return DeleteResult(game_mode=reading.value, deferred=False, deleted=deleted)


async def list_documents(
    redis: RedisReader,
    documents: DocumentStore,
    user_id: UUID,
) -> DocumentListResult:
    reading = await current_mode(redis)
    if reading.active:
        return DocumentListResult(game_mode=reading.value, deferred=True, documents=None)
    rows = await documents.list_for_user(user_id)
    return DocumentListResult(game_mode=reading.value, deferred=False, documents=rows)


async def get_document(
    redis: RedisReader,
    documents: DocumentStore,
    document_id: UUID,
) -> DocumentResult:
    reading = await current_mode(redis)
    if reading.active:
        return DocumentResult(game_mode=reading.value, deferred=True, document=None)
    stored = await documents.get(document_id)
    meta = None if stored is None else stored.meta
    return DocumentResult(game_mode=reading.value, deferred=False, document=meta)


async def create_document(
    redis: RedisReader,
    documents: DocumentStore,
    cipher: Cipher,
    draft_plain: bytes,
    *,
    user_id: UUID,
    doc_type: str,
    file_path: str,
    expires_at: date,
    is_sensitive: bool,
) -> DocumentResult:
    reading = await current_mode(redis)
    if reading.active:
        return DocumentResult(game_mode=reading.value, deferred=True, document=None)
    meta = await documents.insert(
        DocumentDraft(
            user_id=user_id,
            doc_type=doc_type,
            ciphertext=cipher.encrypt(draft_plain),
            file_path=file_path,
            expires_at=expires_at,
            is_sensitive=is_sensitive,
        )
    )
    return DocumentResult(game_mode=reading.value, deferred=False, document=meta)


async def update_document(
    redis: RedisReader,
    documents: DocumentStore,
    cipher: Cipher,
    document_id: UUID,
    *,
    user_id: UUID,
    doc_type: str,
    file_path: str,
    expires_at: date,
    is_sensitive: bool,
    payload: bytes | None,
) -> DocumentResult:
    reading = await current_mode(redis)
    if reading.active:
        return DocumentResult(game_mode=reading.value, deferred=True, document=None)
    current = await documents.get(document_id)
    if current is None:
        return DocumentResult(game_mode=reading.value, deferred=False, document=None)
    ciphertext = current.ciphertext if payload is None else cipher.encrypt(payload)
    meta = await documents.update(
        document_id,
        DocumentDraft(
            user_id=user_id,
            doc_type=doc_type,
            ciphertext=ciphertext,
            file_path=file_path,
            expires_at=expires_at,
            is_sensitive=is_sensitive,
        ),
    )
    return DocumentResult(game_mode=reading.value, deferred=False, document=meta)


async def delete_document(
    redis: RedisReader,
    documents: DocumentStore,
    document_id: UUID,
) -> DeleteResult:
    reading = await current_mode(redis)
    if reading.active:
        return DeleteResult(game_mode=reading.value, deferred=True, deleted=None)
    deleted = await documents.delete(document_id)
    return DeleteResult(game_mode=reading.value, deferred=False, deleted=deleted)


async def read_document(
    redis: RedisReader,
    documents: DocumentStore,
    cipher: Cipher,
    document_id: UUID,
) -> DocumentReadResult:
    reading = await current_mode(redis)
    if reading.active:
        return DocumentReadResult(
            game_mode=reading.value,
            deferred=True,
            document_id=None,
            doc_type=None,
            is_sensitive=None,
            plaintext_base64=None,
        )
    stored = await documents.get(document_id)
    if stored is None:
        return DocumentReadResult(
            game_mode=reading.value,
            deferred=False,
            document_id=None,
            doc_type=None,
            is_sensitive=None,
            plaintext_base64=None,
        )
    plain = cipher.decrypt(stored.ciphertext)
    encoded = base64.b64encode(plain).decode("ascii")
    return DocumentReadResult(
        game_mode=reading.value,
        deferred=False,
        document_id=stored.meta.id,
        doc_type=stored.meta.doc_type,
        is_sensitive=stored.meta.is_sensitive,
        plaintext_base64=encoded,
    )


async def create_portfolio_item(
    redis: RedisReader,
    portfolio: PortfolioStore,
    index: VectorIndex,
    draft: PortfolioDraft,
) -> PortfolioResult:
    reading = await current_mode(redis)
    if reading.active:
        return PortfolioResult(game_mode=reading.value, deferred=True, item=None)
    await index.upsert(
        draft.qdrant_point_id,
        embed_text(draft.description),
        portfolio_payload(draft.id, draft.project_name, draft.role, draft.description),
    )
    try:
        item = await portfolio.insert(draft)
    except Exception:
        await index.delete(draft.qdrant_point_id)
        raise
    return PortfolioResult(game_mode=reading.value, deferred=False, item=item)


async def update_portfolio_item(
    redis: RedisReader,
    portfolio: PortfolioStore,
    index: VectorIndex,
    item_id: UUID,
    draft: PortfolioDraft,
) -> PortfolioResult:
    reading = await current_mode(redis)
    if reading.active:
        return PortfolioResult(game_mode=reading.value, deferred=True, item=None)
    current = await portfolio.get(item_id)
    if current is None:
        return PortfolioResult(game_mode=reading.value, deferred=False, item=None)
    await index.upsert(
        current.qdrant_point_id,
        embed_text(draft.description),
        portfolio_payload(item_id, draft.project_name, draft.role, draft.description),
    )
    stored = PortfolioDraft(
        id=item_id,
        user_id=draft.user_id,
        project_name=draft.project_name,
        role=draft.role,
        description=draft.description,
        tech_stack=draft.tech_stack,
        repo_url=draft.repo_url,
        qdrant_point_id=current.qdrant_point_id,
    )
    item = await portfolio.update(item_id, stored)
    return PortfolioResult(game_mode=reading.value, deferred=False, item=item)


async def delete_portfolio_item(
    redis: RedisReader,
    portfolio: PortfolioStore,
    index: VectorIndex,
    item_id: UUID,
) -> DeleteResult:
    reading = await current_mode(redis)
    if reading.active:
        return DeleteResult(game_mode=reading.value, deferred=True, deleted=None)
    current = await portfolio.get(item_id)
    if current is None:
        return DeleteResult(game_mode=reading.value, deferred=False, deleted=False)
    await index.delete(current.qdrant_point_id)
    deleted = await portfolio.delete(item_id)
    return DeleteResult(game_mode=reading.value, deferred=False, deleted=deleted)


async def search_portfolio(
    redis: RedisReader,
    index: VectorIndex,
    query: str,
    limit: int,
) -> SearchResult:
    reading = await current_mode(redis)
    if reading.active:
        return SearchResult(game_mode=reading.value, deferred=True, hits=None)
    found = await index.search(embed_text(query), clamp_limit(limit))
    hits = [
        PortfolioHit(
            portfolio_id=hit.portfolio_id,
            project_name=hit.project_name,
            role=hit.role,
            description=hit.description,
            score=hit.score,
        )
        for hit in found
    ]
    return SearchResult(game_mode=reading.value, deferred=False, hits=hits)


def profile_http_body(result: ProfileListResult) -> tuple[int, dict[str, object]]:
    """Ответ ``GET /internal/profile``. Несколько строк спека не различает."""

    if result.deferred:
        return 200, {"deferred": True, "profile": None}
    rows = result.profiles or []
    if len(rows) > 1:
        return 409, {"deferred": False, "detail": "профилей больше одного"}
    if not rows:
        return 404, {"deferred": False, "detail": "профиль не найден"}
    return 200, {"deferred": False, "profile": rows[0].model_dump(mode="json")}


@dataclass(frozen=True)
class ResumeRead:
    game_mode: str | None
    deferred: bool
    filename: str | None
    content: bytes | None


async def read_resume(
    redis: RedisReader,
    documents: DocumentStore,
    cipher: Cipher,
) -> ResumeRead:
    reading = await current_mode(redis)
    if reading.active:
        return ResumeRead(game_mode=reading.value, deferred=True, filename=None, content=None)
    stored = await documents.latest_resume()
    if stored is None:
        return ResumeRead(game_mode=reading.value, deferred=False, filename=None, content=None)
    plain = cipher.decrypt(stored.ciphertext)
    return ResumeRead(
        game_mode=reading.value,
        deferred=False,
        filename=resume_filename(stored.meta.file_path),
        content=plain,
    )


def resume_http_body(result: ResumeRead) -> tuple[int, dict[str, object]]:
    if result.deferred:
        return 200, {"deferred": True, "resume": None}
    if result.filename is None or result.content is None:
        return 404, {"deferred": False, "resume": None}
    encoded = base64.b64encode(result.content).decode("ascii")
    return 200, {
        "deferred": False,
        "filename": result.filename,
        "content_base64": encoded,
    }


class VaultTable(DeclarativeBase):
    """Отдельная metadata. ``create_all`` не вызывается: таблицы уже есть в PostgreSQL."""


class ProfileRow(VaultTable):
    """Строка ``user_profile``. Набор колонок — тот же, что в ``core/db/models.py``."""

    __tablename__ = "user_profile"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    full_name: Mapped[str] = mapped_column(String, nullable=False)
    birth_date: Mapped[date] = mapped_column(Date, nullable=False)
    phone: Mapped[str] = mapped_column(String, nullable=False)
    email: Mapped[str] = mapped_column(String, nullable=False)
    telegram_handle: Mapped[str] = mapped_column(String, nullable=False)
    github_url: Mapped[str] = mapped_column(String, nullable=False)
    university: Mapped[str] = mapped_column(String, nullable=False)
    faculty_and_group: Mapped[str] = mapped_column(String, nullable=False)
    t_shirt_size: Mapped[str] = mapped_column(String, nullable=False)
    skills_matrix: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DocumentRow(VaultTable):
    """Строка ``user_documents``."""

    __tablename__ = "user_documents"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    doc_type: Mapped[str] = mapped_column(String, nullable=False)
    encrypted_payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    file_path: Mapped[str] = mapped_column(String, nullable=False)
    expires_at: Mapped[date] = mapped_column(Date, nullable=False)
    is_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PortfolioRow(VaultTable):
    """Строка ``portfolio_items``."""

    __tablename__ = "portfolio_items"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    project_name: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    tech_stack: Mapped[Any] = mapped_column(JSONB, nullable=False)
    repo_url: Mapped[str] = mapped_column(String, nullable=False)
    qdrant_point_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)


def profile_out(row: ProfileRow) -> ProfileOut:
    return ProfileOut(
        id=_as_uuid(row.id, "id"),
        user_id=_as_uuid(row.user_id, "user_id"),
        full_name=row.full_name,
        birth_date=_as_date(row.birth_date, "birth_date"),
        phone=row.phone,
        email=row.email,
        telegram_handle=row.telegram_handle,
        github_url=row.github_url,
        university=row.university,
        faculty_and_group=row.faculty_and_group,
        t_shirt_size=row.t_shirt_size,
        skills_matrix=_as_object(row.skills_matrix, "skills_matrix"),
        updated_at=_as_datetime(row.updated_at, "updated_at"),
    )


def document_meta(row: DocumentRow) -> DocumentMeta:
    return DocumentMeta(
        id=_as_uuid(row.id, "id"),
        user_id=_as_uuid(row.user_id, "user_id"),
        doc_type=row.doc_type,
        file_path=row.file_path,
        expires_at=_as_date(row.expires_at, "expires_at"),
        is_sensitive=bool(row.is_sensitive),
        updated_at=_as_datetime(row.updated_at, "updated_at"),
    )


def portfolio_out(row: PortfolioRow) -> PortfolioOut:
    return PortfolioOut(
        id=_as_uuid(row.id, "id"),
        user_id=_as_uuid(row.user_id, "user_id"),
        project_name=row.project_name,
        role=row.role,
        description=row.description,
        tech_stack=_as_object(row.tech_stack, "tech_stack"),
        repo_url=row.repo_url,
        qdrant_point_id=_as_uuid(row.qdrant_point_id, "qdrant_point_id"),
    )


def _apply_profile(row: ProfileRow, draft: ProfileDraft, now: datetime) -> None:
    row.full_name = draft.full_name
    row.birth_date = draft.birth_date
    row.phone = draft.phone
    row.email = draft.email
    row.telegram_handle = draft.telegram_handle
    row.github_url = draft.github_url
    row.university = draft.university
    row.faculty_and_group = draft.faculty_and_group
    row.t_shirt_size = draft.t_shirt_size
    row.skills_matrix = draft.skills_matrix
    row.updated_at = now


class SqlProfiles:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def list_all(self) -> list[ProfileOut]:
        async with self._factory() as session:
            result = await session.execute(select(ProfileRow).order_by(ProfileRow.updated_at))
            return [profile_out(row) for row in result.scalars().all()]

    async def get_by_user(self, user_id: UUID) -> ProfileOut | None:
        async with self._factory() as session:
            result = await session.execute(select(ProfileRow).where(ProfileRow.user_id == user_id))
            row = result.scalar_one_or_none()
            return None if row is None else profile_out(row)

    async def upsert(self, draft: ProfileDraft) -> ProfileOut:
        async with self._factory() as session:
            result = await session.execute(
                select(ProfileRow).where(ProfileRow.user_id == draft.user_id)
            )
            row = result.scalar_one_or_none()
            now = datetime.now(UTC)
            if row is None:
                row = ProfileRow(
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
                    updated_at=now,
                )
                session.add(row)
            else:
                _apply_profile(row, draft, now)
            out = profile_out(row)
            await session.commit()
            return out

    async def delete_by_user(self, user_id: UUID) -> bool:
        async with self._factory() as session:
            result = await session.execute(select(ProfileRow).where(ProfileRow.user_id == user_id))
            row = result.scalar_one_or_none()
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True


class SqlDocuments:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def list_for_user(self, user_id: UUID) -> list[DocumentMeta]:
        async with self._factory() as session:
            result = await session.execute(
                select(DocumentRow)
                .where(DocumentRow.user_id == user_id)
                .order_by(DocumentRow.updated_at)
            )
            return [document_meta(row) for row in result.scalars().all()]

    async def get(self, document_id: UUID) -> StoredDocument | None:
        async with self._factory() as session:
            row = await session.get(DocumentRow, document_id)
            if row is None:
                return None
            return StoredDocument(
                meta=document_meta(row), ciphertext=_as_bytes(row.encrypted_payload)
            )

    async def insert(self, draft: DocumentDraft) -> DocumentMeta:
        async with self._factory() as session:
            row = DocumentRow(
                id=uuid4(),
                user_id=draft.user_id,
                doc_type=draft.doc_type,
                encrypted_payload=draft.ciphertext,
                file_path=draft.file_path,
                expires_at=draft.expires_at,
                is_sensitive=draft.is_sensitive,
                updated_at=datetime.now(UTC),
            )
            session.add(row)
            meta = document_meta(row)
            await session.commit()
            return meta

    async def update(self, document_id: UUID, draft: DocumentDraft) -> DocumentMeta | None:
        async with self._factory() as session:
            row = await session.get(DocumentRow, document_id)
            if row is None:
                return None
            row.user_id = draft.user_id
            row.doc_type = draft.doc_type
            row.encrypted_payload = draft.ciphertext
            row.file_path = draft.file_path
            row.expires_at = draft.expires_at
            row.is_sensitive = draft.is_sensitive
            row.updated_at = datetime.now(UTC)
            meta = document_meta(row)
            await session.commit()
            return meta

    async def delete(self, document_id: UUID) -> bool:
        async with self._factory() as session:
            row = await session.get(DocumentRow, document_id)
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True

    async def latest_resume(self) -> StoredDocument | None:
        async with self._factory() as session:
            result = await session.execute(
                select(DocumentRow)
                .where(DocumentRow.doc_type == "cv_pdf")
                .order_by(DocumentRow.updated_at.desc())
                .limit(1)
            )
            row = result.scalar_one_or_none()
            if row is None:
                return None
            return StoredDocument(
                meta=document_meta(row), ciphertext=_as_bytes(row.encrypted_payload)
            )


class SqlPortfolio:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def list_for_user(self, user_id: UUID) -> list[PortfolioOut]:
        async with self._factory() as session:
            result = await session.execute(
                select(PortfolioRow)
                .where(PortfolioRow.user_id == user_id)
                .order_by(PortfolioRow.project_name)
            )
            return [portfolio_out(row) for row in result.scalars().all()]

    async def get(self, item_id: UUID) -> PortfolioOut | None:
        async with self._factory() as session:
            row = await session.get(PortfolioRow, item_id)
            return None if row is None else portfolio_out(row)

    async def insert(self, draft: PortfolioDraft) -> PortfolioOut:
        async with self._factory() as session:
            row = PortfolioRow(
                id=draft.id,
                user_id=draft.user_id,
                project_name=draft.project_name,
                role=draft.role,
                description=draft.description,
                tech_stack=draft.tech_stack,
                repo_url=draft.repo_url,
                qdrant_point_id=draft.qdrant_point_id,
            )
            session.add(row)
            out = portfolio_out(row)
            await session.commit()
            return out

    async def update(self, item_id: UUID, draft: PortfolioDraft) -> PortfolioOut | None:
        async with self._factory() as session:
            row = await session.get(PortfolioRow, item_id)
            if row is None:
                return None
            row.user_id = draft.user_id
            row.project_name = draft.project_name
            row.role = draft.role
            row.description = draft.description
            row.tech_stack = draft.tech_stack
            row.repo_url = draft.repo_url
            row.qdrant_point_id = draft.qdrant_point_id
            out = portfolio_out(row)
            await session.commit()
            return out

    async def delete(self, item_id: UUID) -> bool:
        async with self._factory() as session:
            row = await session.get(PortfolioRow, item_id)
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True


class QdrantIndex:
    """Коллекция ``portfolio_items``. Клиент открывается на первом вызове, не в тестах."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._api: Any = None

    async def _open(self) -> Any:
        if self._api is None:
            from qdrant_client import AsyncQdrantClient

            self._api = AsyncQdrantClient(url=self._url)
        client: Any = self._api
        exists: object = await client.collection_exists(COLLECTION)
        if not exists:
            from qdrant_client.http.models import Distance, VectorParams

            await client.create_collection(
                collection_name=COLLECTION,
                vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
            )
        return client

    async def upsert(
        self,
        point_id: UUID,
        vector: list[float],
        payload: dict[str, str],
    ) -> None:
        from qdrant_client.http.models import PointStruct

        client = await self._open()
        await client.upsert(
            collection_name=COLLECTION,
            points=[PointStruct(id=str(point_id), vector=vector, payload=payload)],
        )

    async def delete(self, point_id: UUID) -> None:
        client = await self._open()
        await client.delete(collection_name=COLLECTION, points_selector=[str(point_id)])

    async def search(self, vector: list[float], limit: int) -> list[VectorHit]:
        client = await self._open()
        response: Any = await client.query_points(
            collection_name=COLLECTION,
            query=vector,
            limit=limit,
        )
        points: object = getattr(response, "points", [])
        hits: list[VectorHit] = []
        if isinstance(points, list):
            for point in points:
                raw_id: object = getattr(point, "id", None)
                hits.append(
                    vector_hit(
                        _as_uuid(raw_id, "point id"),
                        _score(getattr(point, "score", 0.0)),
                        getattr(point, "payload", None),
                    )
                )
        return hits

    async def aclose(self) -> None:
        client: Any = self._api
        if client is not None:
            await client.close()


def _query_text(body: object) -> str:
    if isinstance(body, dict):
        raw = body.get("query")
        if isinstance(raw, str):
            return raw
    return ""


@asynccontextmanager
async def lifespan(_server: FastMCP[Any]) -> AsyncIterator[dict[str, Any]]:
    database_url = os.environ.get("DATABASE_URL", "")
    engine = open_engine(database_url)
    redis = AsyncRedisReader(open_redis(redis_url_from_env()))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    cipher = FernetCipher(load_cipher(os.environ.get("VAULT_FERNET_KEY", "")))
    index = QdrantIndex(qdrant_url_from_env())
    runtime = Runtime(
        redis,
        SqlProfiles(factory),
        SqlDocuments(factory),
        SqlPortfolio(factory),
        index,
        cipher,
    )
    _runtime_box.runtime = runtime
    try:
        yield {"runtime": runtime}
    finally:
        _runtime_box.runtime = None
        await index.aclose()
        await redis.aclose()
        await engine.dispose()


mcp: FastMCP[Any] = FastMCP("mcp-vault", lifespan=lifespan)


def _runtime(ctx: Context) -> Runtime:
    found: object = ctx.lifespan_context.get("runtime")
    if isinstance(found, Runtime):
        return found
    msg = "PostgreSQL и Redis не подключены"
    raise RuntimeError(msg)


def _ready() -> Runtime | None:
    return _runtime_box.runtime


@mcp.custom_route("/internal/profile", methods=["GET"], include_in_schema=False)
async def internal_profile(_request: Request) -> Response:
    """Профиль, если строка ровно одна. Снаружи compose порт не публикуется."""

    runtime = _ready()
    if runtime is None:
        return JSONResponse({"detail": "not ready"}, status_code=503)
    result = await list_profiles(runtime.redis, runtime.profiles)
    status, payload = profile_http_body(result)
    return JSONResponse(payload, status_code=status)


@mcp.custom_route("/internal/portfolio/search", methods=["POST"], include_in_schema=False)
async def internal_search(request: Request) -> Response:
    runtime = _ready()
    if runtime is None:
        return JSONResponse({"detail": "not ready"}, status_code=503)
    try:
        body: object = await request.json()
    except ValueError:
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    result = await search_portfolio(runtime.redis, runtime.index, _query_text(body), _SEARCH_CAP)
    return JSONResponse(result.model_dump(mode="json"))


@mcp.custom_route("/internal/resume", methods=["GET"], include_in_schema=False)
async def internal_resume(_request: Request) -> Response:
    """Последний ``cv_pdf``. Байты расшифровываются здесь и в журнал не пишутся."""

    runtime = _ready()
    if runtime is None:
        return JSONResponse({"detail": "not ready"}, status_code=503)
    result = await read_resume(runtime.redis, runtime.documents, runtime.cipher)
    status, payload = resume_http_body(result)
    return JSONResponse(payload, status_code=status)


@mcp.tool(name="list_profiles")
@masks_sensitive_logs
async def list_profiles_tool(ctx: Context) -> ProfileListResult:
    """Все строки ``user_profile``. При GAME_MODE=1 таблица не открывается."""

    runtime = _runtime(ctx)
    return await list_profiles(runtime.redis, runtime.profiles)


@mcp.tool(name="get_profile")
@masks_sensitive_logs
async def get_profile_tool(ctx: Context, user_id: str) -> ProfileResult:
    """Профиль одного ``user_id``."""

    runtime = _runtime(ctx)
    return await get_profile(runtime.redis, runtime.profiles, parse_uuid(user_id, "user_id"))


@mcp.tool(name="upsert_profile")
@masks_sensitive_logs
async def upsert_profile_tool(
    ctx: Context,
    user_id: str,
    full_name: str,
    birth_date: str,
    phone: str,
    email: str,
    telegram_handle: str,
    github_url: str,
    university: str,
    faculty_and_group: str,
    t_shirt_size: str,
    skills_matrix_json: str,
) -> ProfileResult:
    """Создаёт или заменяет профиль. Пользователя в ``users`` не создаёт."""

    runtime = _runtime(ctx)
    draft = ProfileDraft(
        user_id=parse_uuid(user_id, "user_id"),
        full_name=full_name,
        birth_date=parse_date(birth_date, "birth_date"),
        phone=phone,
        email=email,
        telegram_handle=telegram_handle,
        github_url=github_url,
        university=university,
        faculty_and_group=faculty_and_group,
        t_shirt_size=t_shirt_size,
        skills_matrix=parse_object(skills_matrix_json, "skills_matrix"),
    )
    return await upsert_profile(runtime.redis, runtime.profiles, draft)


@mcp.tool(name="delete_profile")
@masks_sensitive_logs
async def delete_profile_tool(ctx: Context, user_id: str) -> DeleteResult:
    """Удаляет профиль по ``user_id``."""

    runtime = _runtime(ctx)
    return await delete_profile(runtime.redis, runtime.profiles, parse_uuid(user_id, "user_id"))


@mcp.tool(name="list_documents")
@masks_sensitive_logs
async def list_documents_tool(ctx: Context, user_id: str) -> DocumentListResult:
    """Метаданные документов. ``encrypted_payload`` не отдаётся."""

    runtime = _runtime(ctx)
    return await list_documents(runtime.redis, runtime.documents, parse_uuid(user_id, "user_id"))


@mcp.tool(name="get_document")
@masks_sensitive_logs
async def get_document_tool(ctx: Context, document_id: str) -> DocumentResult:
    """Метаданные одного документа без расшифровки."""

    runtime = _runtime(ctx)
    return await get_document(
        runtime.redis,
        runtime.documents,
        parse_uuid(document_id, "document_id"),
    )


@mcp.tool(name="create_document")
@masks_sensitive_logs
async def create_document_tool(
    ctx: Context,
    user_id: str,
    doc_type: str,
    payload_base64: str,
    file_path: str,
    expires_at: str,
    is_sensitive: bool,
) -> DocumentResult:
    """Шифрует байты Fernet и пишет их в ``encrypted_payload``."""

    runtime = _runtime(ctx)
    return await create_document(
        runtime.redis,
        runtime.documents,
        runtime.cipher,
        decode_payload(payload_base64),
        user_id=parse_uuid(user_id, "user_id"),
        doc_type=require_doc_type(doc_type),
        file_path=file_path,
        expires_at=parse_date(expires_at, "expires_at"),
        is_sensitive=is_sensitive,
    )


@mcp.tool(name="update_document")
@masks_sensitive_logs
async def update_document_tool(
    ctx: Context,
    document_id: str,
    user_id: str,
    doc_type: str,
    file_path: str,
    expires_at: str,
    is_sensitive: bool,
    payload_base64: str | None = None,
) -> DocumentResult:
    """Меняет метаданные. Без ``payload_base64`` шифротекст остаётся прежним."""

    runtime = _runtime(ctx)
    payload = None if payload_base64 is None else decode_payload(payload_base64)
    return await update_document(
        runtime.redis,
        runtime.documents,
        runtime.cipher,
        parse_uuid(document_id, "document_id"),
        user_id=parse_uuid(user_id, "user_id"),
        doc_type=require_doc_type(doc_type),
        file_path=file_path,
        expires_at=parse_date(expires_at, "expires_at"),
        is_sensitive=is_sensitive,
        payload=payload,
    )


@mcp.tool(name="delete_document")
@masks_sensitive_logs
async def delete_document_tool(ctx: Context, document_id: str) -> DeleteResult:
    """Удаляет документ."""

    runtime = _runtime(ctx)
    return await delete_document(
        runtime.redis,
        runtime.documents,
        parse_uuid(document_id, "document_id"),
    )


@mcp.tool(name="read_document")
@masks_sensitive_logs
async def read_document_tool(ctx: Context, document_id: str) -> DocumentReadResult:
    """Расшифровывает payload в памяти ответа. В журнал байты не попадают."""

    runtime = _runtime(ctx)
    return await read_document(
        runtime.redis,
        runtime.documents,
        runtime.cipher,
        parse_uuid(document_id, "document_id"),
    )


@mcp.tool(name="list_portfolio")
@masks_sensitive_logs
async def list_portfolio_tool(ctx: Context, user_id: str) -> PortfolioListResult:
    """Проекты одного пользователя."""

    runtime = _runtime(ctx)
    reading = await current_mode(runtime.redis)
    if reading.active:
        return PortfolioListResult(game_mode=reading.value, deferred=True, items=None)
    items = await runtime.portfolio.list_for_user(parse_uuid(user_id, "user_id"))
    return PortfolioListResult(game_mode=reading.value, deferred=False, items=items)


@mcp.tool(name="get_portfolio")
@masks_sensitive_logs
async def get_portfolio_tool(ctx: Context, item_id: str) -> PortfolioResult:
    """Один проект по первичному ключу."""

    runtime = _runtime(ctx)
    reading = await current_mode(runtime.redis)
    if reading.active:
        return PortfolioResult(game_mode=reading.value, deferred=True, item=None)
    item = await runtime.portfolio.get(parse_uuid(item_id, "item_id"))
    return PortfolioResult(game_mode=reading.value, deferred=False, item=item)


@mcp.tool(name="create_portfolio")
@masks_sensitive_logs
async def create_portfolio_tool(
    ctx: Context,
    user_id: str,
    project_name: str,
    role: str,
    description: str,
    tech_stack_json: str,
    repo_url: str,
) -> PortfolioResult:
    """Пишет строку и индексирует ``description`` в Qdrant."""

    runtime = _runtime(ctx)
    item_id = uuid4()
    draft = PortfolioDraft(
        id=item_id,
        user_id=parse_uuid(user_id, "user_id"),
        project_name=project_name,
        role=role,
        description=description,
        tech_stack=parse_object(tech_stack_json, "tech_stack"),
        repo_url=repo_url,
        qdrant_point_id=uuid4(),
    )
    return await create_portfolio_item(runtime.redis, runtime.portfolio, runtime.index, draft)


@mcp.tool(name="update_portfolio")
@masks_sensitive_logs
async def update_portfolio_tool(
    ctx: Context,
    item_id: str,
    user_id: str,
    project_name: str,
    role: str,
    description: str,
    tech_stack_json: str,
    repo_url: str,
) -> PortfolioResult:
    """Обновляет строку и переиндексирует описание. ``qdrant_point_id`` не меняется."""

    runtime = _runtime(ctx)
    parsed = parse_uuid(item_id, "item_id")
    draft = PortfolioDraft(
        id=parsed,
        user_id=parse_uuid(user_id, "user_id"),
        project_name=project_name,
        role=role,
        description=description,
        tech_stack=parse_object(tech_stack_json, "tech_stack"),
        repo_url=repo_url,
        qdrant_point_id=parsed,
    )
    return await update_portfolio_item(
        runtime.redis,
        runtime.portfolio,
        runtime.index,
        parsed,
        draft,
    )


@mcp.tool(name="delete_portfolio")
@masks_sensitive_logs
async def delete_portfolio_tool(ctx: Context, item_id: str) -> DeleteResult:
    """Удаляет точку Qdrant и строку ``portfolio_items``."""

    runtime = _runtime(ctx)
    return await delete_portfolio_item(
        runtime.redis,
        runtime.portfolio,
        runtime.index,
        parse_uuid(item_id, "item_id"),
    )


@mcp.tool(name="search_portfolio")
@masks_sensitive_logs
async def search_portfolio_tool(ctx: Context, query: str, limit: int = 5) -> SearchResult:
    """Семантический поиск по описаниям. Лимит не больше 10."""

    runtime = _runtime(ctx)
    return await search_portfolio(runtime.redis, runtime.index, query, limit)


if __name__ == "__main__":
    mcp.run(transport="sse", host="0.0.0.0", port=8000)
