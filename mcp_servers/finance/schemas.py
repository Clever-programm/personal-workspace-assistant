"""Контракты Pydantic v2 для mcp-finance.

Инструменты пишут только в ``finance_accounts``, ``envelopes`` и ``transactions``.
Колонок сверх ERD здесь нет.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class GameModeReading(BaseModel):
    """Значение ключа Redis ``GAME_MODE``. Активен только при строке ``1``."""

    model_config = ConfigDict(extra="forbid")

    value: str | None
    active: bool


class IngestResult(BaseModel):
    """Ответ на банковский пуш.

    ``deferred`` — Game Mode, база не открывалась. ``duplicate`` — та же сумма,
    время и магазин уже есть в ``transactions``. ``warnings`` — пороги 80 и 100.
    """

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    duplicate: bool | None
    transaction_id: UUID | None
    envelope_id: UUID | None
    balance: Decimal | None
    spent: Decimal | None
    warnings: list[str] | None


class StatementResult(BaseModel):
    """Итог разбора CSV или PDF. ``warnings`` считаются после всех новых расходов."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    inserted: int | None
    duplicates: int | None
    envelope_id: UUID | None
    balance: Decimal | None
    spent: Decimal | None
    warnings: list[str] | None
