"""Контракты Pydantic v2 для mcp-browser-agent.

Отдельной таблицы Human-in-the-Loop в ERD нет. ``PENDING_CONFIRMATION``
возвращается инструментом, сессия браузера лежит в Redis. ``tasks.status``
этим словом не заполняется: в комментарии колонки его нет.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

PENDING_CONFIRMATION = "PENDING_CONFIRMATION"


class GameModeReading(BaseModel):
    """Значение ключа Redis ``GAME_MODE``. Активен только при строке ``1``."""

    model_config = ConfigDict(extra="forbid")

    value: str | None
    active: bool


class FormField(BaseModel):
    """Поле формы, снятое со страницы. Не колонка PostgreSQL."""

    model_config = ConfigDict(extra="forbid")

    name: str = ""
    field_id: str = ""
    tag: str
    input_type: str = ""
    label: str = ""
    placeholder: str = ""
    required: bool = False
    options: list[str] = []


class SessionState(BaseModel):
    """Состояние Playwright в Redis. Значений полей профиля здесь нет."""

    model_config = ConfigDict(extra="forbid")

    url: str
    title: str
    extra_instructions: str
    storage_state: dict[str, Any]
    created_at: datetime


class FillResult(BaseModel):
    """Черновик формы. Submit на этом шаге не нажимается."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    status: str | None
    session_id: str | None
    screenshot_base64: str | None
    filled: int | None
    resume_attached: bool | None
    detail: str | None


class SubmitResult(BaseModel):
    """Ответ второго шага. ``task_id`` — строка ``tasks`` после успешного клика."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    submitted: bool | None
    task_id: UUID | None
    detail: str | None
