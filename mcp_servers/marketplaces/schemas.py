"""Контракты Pydantic v2 для mcp-marketplaces.

Читается и обновляется только ``marketplace_orders``. Отдельной таблицы
наблюдаемых товаров в ERD нет: сравнение цены приходит аргументом вызова.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class GameModeReading(BaseModel):
    """Значение ключа Redis ``GAME_MODE``. Активен только при строке ``1``."""

    model_config = ConfigDict(extra="forbid")

    value: str | None
    active: bool


class OrderStatusChange(BaseModel):
    """Статус заказа после опроса адаптера. Название товара наружу не отдаётся."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    platform: str
    external_order_id: str
    status: str
    expected_delivery: datetime
    changed: bool


class OrderSyncList(BaseModel):
    """``deferred`` — Game Mode, сеть и база не открывались.

    ``skipped_platforms`` — платформы строк, для которых адаптера нет.
    Спека не задаёт, какие статусы считать завершёнными, поэтому читаются все строки.
    """

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    orders: list[OrderStatusChange] | None
    skipped_platforms: list[str] | None


class PriceDrop(BaseModel):
    """Текущая цена ниже переданной. Разница — ``last_price - current_price``."""

    model_config = ConfigDict(extra="forbid")

    platform: str
    product_id: str
    last_price: Decimal
    current_price: Decimal
    drop: Decimal


class PriceDropList(BaseModel):
    """``drops`` содержит только подешевевшие позиции, не весь список проверки."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    checked: int | None
    drops: list[PriceDrop] | None
