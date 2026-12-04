"""Контракты Pydantic v2 для mcp-vault.

Инструменты читают и пишут ``user_profile``, ``user_documents`` и
``portfolio_items``. Колонок сверх ERD здесь нет. Fernet относится к
``encrypted_payload``: у профиля нет колонки под шифротекст.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class GameModeReading(BaseModel):
    """Значение ключа Redis ``GAME_MODE``. Активен только при строке ``1``."""

    model_config = ConfigDict(extra="forbid")

    value: str | None
    active: bool


class ProfileOut(BaseModel):
    """Строка ``user_profile`` как в ERD. Значения колонок не перекодируются."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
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
    updated_at: datetime


class ProfileResult(BaseModel):
    """Один профиль. ``profile`` пустой, если строки нет или включён Game Mode."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    profile: ProfileOut | None


class ProfileListResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    profiles: list[ProfileOut] | None


class DocumentMeta(BaseModel):
    """Метаданные ``user_documents``. ``encrypted_payload`` в ответ не входит."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    user_id: UUID
    doc_type: str
    file_path: str
    expires_at: date
    is_sensitive: bool
    updated_at: datetime


class DocumentResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    document: DocumentMeta | None


class DocumentListResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    documents: list[DocumentMeta] | None


class DocumentReadResult(BaseModel):
    """Расшифровка в памяти. В журнал это поле попадает уже замаскированным."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    document_id: UUID | None
    doc_type: str | None
    is_sensitive: bool | None
    plaintext_base64: str | None


class DeleteResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    deleted: bool | None


class PortfolioOut(BaseModel):
    """Строка ``portfolio_items``. ``qdrant_point_id`` — точка коллекции, не таблица."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    user_id: UUID
    project_name: str
    role: str
    description: str
    tech_stack: dict[str, Any]
    repo_url: str
    qdrant_point_id: UUID


class PortfolioResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    item: PortfolioOut | None


class PortfolioListResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    items: list[PortfolioOut] | None


class PortfolioHit(BaseModel):
    """Совпадение поиска. Текст берётся из payload точки, не из новой таблицы."""

    model_config = ConfigDict(extra="forbid")

    portfolio_id: UUID | None
    project_name: str
    role: str
    description: str
    score: float


class SearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    hits: list[PortfolioHit] | None
