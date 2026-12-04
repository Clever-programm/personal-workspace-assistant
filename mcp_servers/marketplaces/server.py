"""mcp-marketplaces: статусы заказов Ozon и Wildberries и сравнение цен.

Образ копирует только ``server.py`` и ``schemas.py``, поэтому модуль не импортирует ``core/``.
Пишется только ``marketplace_orders``: ``status``, ``expected_delivery``, ``updated_at``.
Цену заказа адаптер не затирает — это цена покупки, а не витрины.

Имена учётных данных спека не задаёт. Пока сервер читает ``OZON_CLIENT_ID``,
``OZON_API_KEY`` и ``WILDBERRIES_TOKEN``. Яндекс Маркет из спеки здесь не реализован:
контракта HTTP для него нет. Конечные статусы спека тоже не перечисляет, поэтому
обновляются все строки таблицы, а не выдуманный набор «активных».

Наблюдаемых товаров в ERD нет. Падение цены считается от ``last_price`` аргумента.
Дата без времени в ответе маркетплейса становится полуночью UTC.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from uuid import UUID

import httpx
from fastmcp import FastMCP
from fastmcp.server.context import Context
from redis.asyncio import Redis
from sqlalchemy import DateTime, Numeric, String, select
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from schemas import (
    GameModeReading,
    OrderStatusChange,
    OrderSyncList,
    PriceDrop,
    PriceDropList,
)

GAME_MODE_KEY = "GAME_MODE"
_ASYNCPG_PREFIX = "postgresql+asyncpg://"
_DEFAULT_REDIS_URL = "redis://redis:6379/0"
_OZON_BASE = "https://api-seller.ozon.ru"
_WB_ORDERS = "https://marketplace-api.wildberries.ru"
_WB_PRICES = "https://discounts-prices-api.wildberries.ru"
_KNOWN = frozenset({"ozon", "wildberries"})
_WATCH_FIELDS = frozenset({"platform", "product_id", "last_price"})


class RedisReader(Protocol):
    """Минимум клиента Redis с ``decode_responses``: чтение одного ключа."""

    async def get(self, name: str) -> str | None: ...


@dataclass(frozen=True)
class OrderView:
    """Строка ``marketplace_orders`` без ``item_name`` и ``price``."""

    id: UUID
    platform: str
    external_order_id: str
    status: str
    expected_delivery: datetime


@dataclass(frozen=True)
class OrderUpdate:
    """Ответ адаптера. ``expected_delivery is None`` — дату в базе не трогать."""

    status: str
    expected_delivery: datetime | None


@dataclass(frozen=True)
class PriceWatch:
    platform: str
    product_id: str
    last_price: Decimal


class OrderStore(Protocol):
    async def list_orders(self) -> list[OrderView]: ...

    async def save_status(
        self,
        order_id: UUID,
        status: str,
        expected_delivery: datetime,
        updated_at: datetime,
    ) -> None: ...


class MarketplaceClient(Protocol):
    platform: str

    async def order_update(self, external_order_id: str) -> OrderUpdate: ...

    async def current_price(self, product_id: str) -> Decimal: ...


class Runtime:
    def __init__(self, redis: RedisReader, store: OrderStore) -> None:
        self.redis = redis
        self.store = store


def game_mode_active(value: str | None) -> bool:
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


def open_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(require_database_url(database_url), pool_pre_ping=True)


def open_redis(url: str) -> Redis:
    return Redis.from_url(url, decode_responses=True)


class AsyncRedisReader:
    def __init__(self, client: Redis) -> None:
        self._client = client

    async def get(self, name: str) -> str | None:
        value: object = await self._client.get(name)
        if isinstance(value, str) or value is None:
            return value
        return None

    async def aclose(self) -> None:
        await self._client.aclose()


def price_drop(last_price: Decimal, current_price: Decimal) -> Decimal | None:
    """Падение — строго меньшая витринная цена. Рост и равенство сюда не входят."""

    if current_price < last_price:
        return last_price - current_price
    return None


def as_mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        msg = "Маркетплейс: ожидался объект"
        raise RuntimeError(msg)
    mapped: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            msg = "Маркетплейс: ключ не строка"
            raise RuntimeError(msg)
        mapped[key] = item
    return mapped


def req_str(row: dict[str, object], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        msg = f"Маркетплейс: поле {key} не строка"
        raise RuntimeError(msg)
    return value.strip()


def parse_decimal(value: object) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        msg = "Цена должна быть строкой или целым"
        raise RuntimeError(msg)
    if isinstance(value, int):
        amount = Decimal(value)
    elif isinstance(value, str):
        try:
            amount = Decimal(value.strip())
        except InvalidOperation as exc:
            msg = "Цена не является числом"
            raise RuntimeError(msg) from exc
    else:
        msg = "Цена должна быть строкой или целым"
        raise RuntimeError(msg)
    if amount < 0:
        msg = "Цена не может быть отрицательной"
        raise RuntimeError(msg)
    return amount


def parse_timestamp(value: object) -> datetime:
    """Дата ``YYYY-MM-DD`` становится полуночью UTC. Часовой пояс обязателен у даты-времени."""

    if not isinstance(value, str) or not value.strip():
        msg = "Время маркетплейса должно быть строкой ISO-8601"
        raise RuntimeError(msg)
    text = value.strip().replace("Z", "+00:00")
    try:
        if len(text) == 10:
            day = date.fromisoformat(text)
            return datetime(day.year, day.month, day.day, tzinfo=UTC)
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        msg = "Время маркетплейса должно быть строкой ISO-8601"
        raise RuntimeError(msg) from exc
    if parsed.tzinfo is None:
        msg = "Время маркетплейса должно содержать часовой пояс"
        raise RuntimeError(msg)
    return parsed


def parse_ozon_order(payload: object) -> OrderUpdate:
    result = as_mapping(as_mapping(payload).get("result"))
    delivery: datetime | None = None
    if result.get("shipment_date") is not None:
        delivery = parse_timestamp(result.get("shipment_date"))
    return OrderUpdate(status=req_str(result, "status"), expected_delivery=delivery)


def parse_ozon_price(payload: object) -> Decimal:
    items = as_mapping(payload).get("items")
    if not isinstance(items, list) or not items:
        msg = "Ozon: цена не найдена"
        raise RuntimeError(msg)
    price = as_mapping(as_mapping(items[0]).get("price"))
    return parse_decimal(price.get("price"))


def parse_wb_order(payload: object, external_order_id: str) -> OrderUpdate:
    orders = as_mapping(payload).get("orders")
    if not isinstance(orders, list):
        msg = "Wildberries: ожидался список заказов"
        raise RuntimeError(msg)
    for item in orders:
        row = as_mapping(item)
        identity = row.get("id")
        if isinstance(identity, int) and not isinstance(identity, bool):
            text = str(identity)
        elif isinstance(identity, str):
            text = identity.strip()
        else:
            continue
        if text == external_order_id:
            return OrderUpdate(
                status=req_str(row, "supplierStatus"),
                expected_delivery=None,
            )
    msg = "Wildberries: заказ не найден"
    raise RuntimeError(msg)


def parse_wb_price(payload: object) -> Decimal:
    data = as_mapping(as_mapping(payload).get("data"))
    goods = data.get("listGoods")
    if not isinstance(goods, list) or not goods:
        msg = "Wildberries: цена не найдена"
        raise RuntimeError(msg)
    sizes = as_mapping(goods[0]).get("sizes")
    if not isinstance(sizes, list) or not sizes:
        msg = "Wildberries: цена не найдена"
        raise RuntimeError(msg)
    return parse_decimal(as_mapping(sizes[0]).get("price"))


async def api_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, object] | None,
    params: dict[str, str] | None,
    what: str,
) -> object:
    if method == "GET":
        response = await client.get(url, headers=headers, params=params)
    else:
        response = await client.post(url, headers=headers, json=json_body)
    if response.status_code >= 400:
        msg = f"{what}: HTTP {response.status_code}"
        raise RuntimeError(msg)
    try:
        payload: object = response.json()
    except ValueError as exc:
        msg = f"{what}: не JSON"
        raise RuntimeError(msg) from exc
    return payload


def _http() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=30.0, follow_redirects=False)


class OzonClient:
    """Seller API: статус отправления FBS и цена по offer_id."""

    platform = "ozon"

    def __init__(self, client_id: str, api_key: str, base_url: str = _OZON_BASE) -> None:
        self._client_id = client_id
        self._api_key = api_key
        self._base = base_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {
            "Client-Id": self._client_id,
            "Api-Key": self._api_key,
            "Content-Type": "application/json",
        }

    async def order_update(self, external_order_id: str) -> OrderUpdate:
        async with _http() as client:
            payload = await api_json(
                client,
                "POST",
                f"{self._base}/v3/posting/fbs/get",
                headers=self._headers(),
                json_body={"posting_number": external_order_id},
                params=None,
                what="Ozon order",
            )
        return parse_ozon_order(payload)

    async def current_price(self, product_id: str) -> Decimal:
        body: dict[str, object] = {
            "filter": {"offer_id": [product_id], "visibility": "ALL"},
            "limit": 1,
        }
        async with _http() as client:
            payload = await api_json(
                client,
                "POST",
                f"{self._base}/v5/product/info/prices",
                headers=self._headers(),
                json_body=body,
                params=None,
                what="Ozon price",
            )
        return parse_ozon_price(payload)


class WildberriesClient:
    """Marketplace API для статуса и Discounts Prices API для витринной цены."""

    platform = "wildberries"

    def __init__(
        self,
        token: str,
        orders_base: str = _WB_ORDERS,
        prices_base: str = _WB_PRICES,
    ) -> None:
        self._token = token
        self._orders = orders_base.rstrip("/")
        self._prices = prices_base.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": self._token}

    async def order_update(self, external_order_id: str) -> OrderUpdate:
        if not external_order_id.isdigit():
            msg = "Wildberries external_order_id должен быть целым"
            raise RuntimeError(msg)
        async with _http() as client:
            payload = await api_json(
                client,
                "POST",
                f"{self._orders}/api/v3/orders/status",
                headers=self._headers(),
                json_body={"orders": [int(external_order_id)]},
                params=None,
                what="Wildberries order",
            )
        return parse_wb_order(payload, external_order_id)

    async def current_price(self, product_id: str) -> Decimal:
        if not product_id.isdigit():
            msg = "Wildberries product_id должен быть целым"
            raise RuntimeError(msg)
        async with _http() as client:
            payload = await api_json(
                client,
                "GET",
                f"{self._prices}/api/v2/list/goods/filter",
                headers=self._headers(),
                json_body=None,
                params={"limit": "1", "filterNmID": product_id},
                what="Wildberries price",
            )
        return parse_wb_price(payload)


def clients_from_env() -> dict[str, MarketplaceClient]:
    """Пустая пара переменных — адаптера нет. Заполнена только одна — ошибка конфигурации."""

    clients: dict[str, MarketplaceClient] = {}
    client_id = os.environ.get("OZON_CLIENT_ID", "").strip()
    api_key = os.environ.get("OZON_API_KEY", "").strip()
    if bool(client_id) != bool(api_key):
        msg = "OZON_CLIENT_ID and OZON_API_KEY are not set"
        raise RuntimeError(msg)
    if client_id and api_key:
        clients["ozon"] = OzonClient(client_id, api_key)
    token = os.environ.get("WILDBERRIES_TOKEN", "").strip()
    if token:
        clients["wildberries"] = WildberriesClient(token)
    return clients


def parse_watches(raw: str) -> list[PriceWatch]:
    try:
        payload: object = json.loads(raw)
    except json.JSONDecodeError as exc:
        msg = "watches_json должен быть JSON-массивом"
        raise RuntimeError(msg) from exc
    if not isinstance(payload, list):
        msg = "watches_json должен быть JSON-массивом"
        raise RuntimeError(msg)
    watches: list[PriceWatch] = []
    for item in payload:
        row = as_mapping(item)
        unknown = [key for key in row if key not in _WATCH_FIELDS]
        if unknown or set(_WATCH_FIELDS) - set(row):
            msg = "Наблюдение должно содержать platform, product_id и last_price"
            raise RuntimeError(msg)
        platform = req_str(row, "platform").casefold()
        if platform not in _KNOWN:
            msg = "Платформа наблюдения не поддерживается"
            raise RuntimeError(msg)
        product_id = req_str(row, "product_id")
        watches.append(
            PriceWatch(
                platform=platform,
                product_id=product_id,
                last_price=parse_decimal(row.get("last_price")),
            )
        )
    return watches


async def sync_orders(
    redis: RedisReader,
    store: OrderStore,
    clients: Mapping[str, MarketplaceClient],
) -> OrderSyncList:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return OrderSyncList(
            game_mode=reading.value,
            deferred=True,
            orders=None,
            skipped_platforms=None,
        )
    orders = await store.list_orders()
    grouped: dict[str, list[OrderView]] = {}
    skipped: set[str] = set()
    for order in orders:
        key = order.platform.casefold()
        if key not in _KNOWN:
            skipped.add(order.platform)
            continue
        grouped.setdefault(key, []).append(order)
    missing = [name for name in sorted(grouped) if name not in clients]
    if missing:
        msg = "Нет учётных данных адаптера: " + ", ".join(missing)
        raise RuntimeError(msg)
    changes: list[OrderStatusChange] = []
    now = datetime.now(UTC)
    for key in sorted(grouped):
        client = clients[key]
        for order in grouped[key]:
            update = await client.order_update(order.external_order_id)
            delivery = (
                order.expected_delivery
                if update.expected_delivery is None
                else update.expected_delivery
            )
            changed = update.status != order.status or delivery != order.expected_delivery
            if changed:
                await store.save_status(order.id, update.status, delivery, now)
            changes.append(
                OrderStatusChange(
                    id=order.id,
                    platform=order.platform,
                    external_order_id=order.external_order_id,
                    status=update.status,
                    expected_delivery=delivery,
                    changed=changed,
                )
            )
    return OrderSyncList(
        game_mode=reading.value,
        deferred=False,
        orders=changes,
        skipped_platforms=sorted(skipped),
    )


async def collect_price_drops(
    redis: RedisReader,
    clients: Mapping[str, MarketplaceClient],
    watches: list[PriceWatch],
) -> PriceDropList:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return PriceDropList(
            game_mode=reading.value,
            deferred=True,
            checked=None,
            drops=None,
        )
    needed = {watch.platform for watch in watches}
    missing = [name for name in sorted(needed) if name not in clients]
    if missing:
        msg = "Нет учётных данных адаптера: " + ", ".join(missing)
        raise RuntimeError(msg)
    drops: list[PriceDrop] = []
    for watch in watches:
        current = await clients[watch.platform].current_price(watch.product_id)
        diff = price_drop(watch.last_price, current)
        if diff is None:
            continue
        drops.append(
            PriceDrop(
                platform=watch.platform,
                product_id=watch.product_id,
                last_price=watch.last_price,
                current_price=current,
                drop=diff,
            )
        )
    return PriceDropList(
        game_mode=reading.value,
        deferred=False,
        checked=len(watches),
        drops=drops,
    )


class MarketTable(DeclarativeBase):
    """Отдельная metadata. ``create_all`` не вызывается."""


class OrderRow(MarketTable):
    """Строка ``marketplace_orders``. Набор колонок — тот же, что в ``core/db/models.py``."""

    __tablename__ = "marketplace_orders"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    platform: Mapped[str] = mapped_column(String, nullable=False)
    external_order_id: Mapped[str] = mapped_column(String, nullable=False)
    item_name: Mapped[str] = mapped_column(String, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    expected_delivery: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SqlOrderStore:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def list_orders(self) -> list[OrderView]:
        async with self._factory() as session:
            result = await session.execute(select(OrderRow))
            views: list[OrderView] = []
            for row in result.scalars().all():
                views.append(
                    OrderView(
                        id=row.id,
                        platform=row.platform,
                        external_order_id=row.external_order_id,
                        status=row.status,
                        expected_delivery=row.expected_delivery,
                    )
                )
            return views

    async def save_status(
        self,
        order_id: UUID,
        status: str,
        expected_delivery: datetime,
        updated_at: datetime,
    ) -> None:
        async with self._factory() as session:
            row = await session.get(OrderRow, order_id)
            if row is None:
                msg = "Заказ не найден"
                raise RuntimeError(msg)
            row.status = status
            row.expected_delivery = expected_delivery
            row.updated_at = updated_at
            await session.commit()


@asynccontextmanager
async def lifespan(_server: FastMCP[Any]) -> AsyncIterator[dict[str, Any]]:
    database_url = os.environ.get("DATABASE_URL", "")
    engine = open_engine(database_url)
    redis = AsyncRedisReader(open_redis(redis_url_from_env()))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield {"runtime": Runtime(redis, SqlOrderStore(factory))}
    finally:
        await redis.aclose()
        await engine.dispose()


mcp: FastMCP[Any] = FastMCP("mcp-marketplaces", lifespan=lifespan)


def _runtime(ctx: Context) -> Runtime:
    found: object = ctx.lifespan_context.get("runtime")
    if isinstance(found, Runtime):
        return found
    msg = "PostgreSQL и Redis не подключены"
    raise RuntimeError(msg)


@mcp.tool
async def sync_order_statuses(ctx: Context) -> OrderSyncList:
    """Обновляет статус всех заказов Ozon и Wildberries. Прочие платформы пропускает."""

    runtime = _runtime(ctx)
    reading = read_game_mode(await runtime.redis.get(GAME_MODE_KEY))
    if reading.active:
        return OrderSyncList(
            game_mode=reading.value,
            deferred=True,
            orders=None,
            skipped_platforms=None,
        )
    return await sync_orders(runtime.redis, runtime.store, clients_from_env())


@mcp.tool
async def check_price_drops(ctx: Context, watches_json: str) -> PriceDropList:
    """Сравнивает витринную цену с last_price. Список наблюдения в базе не хранится."""

    runtime = _runtime(ctx)
    reading = read_game_mode(await runtime.redis.get(GAME_MODE_KEY))
    if reading.active:
        return PriceDropList(
            game_mode=reading.value,
            deferred=True,
            checked=None,
            drops=None,
        )
    watches = parse_watches(watches_json)
    return await collect_price_drops(runtime.redis, clients_from_env(), watches)


if __name__ == "__main__":
    mcp.run(transport="sse", host="0.0.0.0", port=8000)
