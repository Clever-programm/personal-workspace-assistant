"""Контракты Pydantic v2 эталонного MCP-сервера.

Доменных инструментов здесь нет: схемы описывают чтение ключа ``GAME_MODE``
и проверку соединения с PostgreSQL. Таблиц, которых нет в ``ARCHITECTURE.md``,
эталон не вводит.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class GameModeReading(BaseModel):
    """Значение ключа Redis ``GAME_MODE``. Активен только при строке ``1``."""

    model_config = ConfigDict(extra="forbid")

    value: str | None
    active: bool


class TemplateStatus(BaseModel):
    """Ответ эталонного инструмента.

    ``deferred`` — фоновую работу надо отложить. ``postgres_ok`` заполняется
    только когда Game Mode выключен: это ``SELECT 1``, не чтение таблиц.
    """

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    postgres_ok: bool | None
