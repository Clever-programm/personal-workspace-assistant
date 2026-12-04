from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import respx

from schemas import OrderStatusChange, OrderSyncList, PriceDrop, PriceDropList
from server import (
    OrderUpdate,
    OrderView,
    OzonClient,
    PriceWatch,
    WildberriesClient,
    clients_from_env,
    collect_price_drops,
    game_mode_active,
    lifespan,
    mcp,
    parse_ozon_order,
    price_drop,
    sync_orders,
)

ORDER = UUID("00000000-0000-0000-0000-000000000010")
WHEN = datetime(2026, 12, 10, tzinfo=UTC)


class FakeRedis:
    def __init__(self, value: str | None) -> None:
        self.value = value

    async def get(self, name: str) -> str | None:
        return self.value


class MemoryStore:
    def __init__(self, orders: list[OrderView]) -> None:
        self.orders = orders
        self.saved: list[tuple[UUID, str]] = []

    async def list_orders(self) -> list[OrderView]:
        return list(self.orders)

    async def save_status(
        self,
        order_id: UUID,
        status: str,
        expected_delivery: datetime,
        updated_at: datetime,
    ) -> None:
        self.saved.append((order_id, status))
        assert updated_at.tzinfo is not None
        assert expected_delivery.tzinfo is not None


class FakeOzon:
    platform = "ozon"

    def __init__(self, status: str = "delivering", price: str = "80") -> None:
        self.status = status
        self.price = Decimal(price)
        self.orders: list[str] = []

    async def order_update(self, external_order_id: str) -> OrderUpdate:
        self.orders.append(external_order_id)
        return OrderUpdate(status=self.status, expected_delivery=None)

    async def current_price(self, product_id: str) -> Decimal:
        assert product_id
        return self.price


def _clear(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OZON_CLIENT_ID", "OZON_API_KEY", "WILDBERRIES_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def test_game_mode_is_active_only_for_one() -> None:
    assert game_mode_active("1") is True
    assert game_mode_active(None) is False


def test_price_drop_is_strictly_lower() -> None:
    assert price_drop(Decimal("100"), Decimal("80")) == Decimal("20")
    assert price_drop(Decimal("100"), Decimal("100")) is None
    assert price_drop(Decimal("100"), Decimal("120")) is None


def test_ozon_date_only_is_midnight_utc() -> None:
    update = parse_ozon_order({"result": {"status": "delivering", "shipment_date": "2026-12-10"}})
    assert update.expected_delivery == WHEN


def test_server_does_not_import_core() -> None:
    source = Path(__file__).resolve().parents[1].joinpath("server.py").read_text(encoding="utf-8")
    assert "import core" not in source
    assert "from core" not in source
    assert "yandex" not in source.casefold()


@pytest.mark.asyncio
async def test_game_mode_does_not_list_orders_or_call_the_adapter() -> None:
    store = MemoryStore([])
    client = FakeOzon()
    result = await sync_orders(FakeRedis("1"), store, {"ozon": client})
    assert result == OrderSyncList(
        game_mode="1",
        deferred=True,
        orders=None,
        skipped_platforms=None,
    )
    prices = await collect_price_drops(
        FakeRedis("1"),
        {"ozon": client},
        [PriceWatch("ozon", "sku", Decimal("10"))],
    )
    assert prices.deferred is True
    assert client.orders == []


@pytest.mark.asyncio
async def test_sync_updates_ozon_and_skips_an_unknown_platform() -> None:
    store = MemoryStore(
        [
            OrderView(ORDER, "ozon", "123-1", "awaiting", WHEN),
            OrderView(
                UUID("00000000-0000-0000-0000-000000000011"),
                "yandex",
                "9",
                "new",
                WHEN,
            ),
        ]
    )
    result = await sync_orders(FakeRedis("0"), store, {"ozon": FakeOzon()})
    assert result.skipped_platforms == ["yandex"]
    assert result.orders == [
        OrderStatusChange(
            id=ORDER,
            platform="ozon",
            external_order_id="123-1",
            status="delivering",
            expected_delivery=WHEN,
            changed=True,
        )
    ]
    assert store.saved == [(ORDER, "delivering")]


@pytest.mark.asyncio
async def test_sync_without_credentials_does_not_call_http(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear(monkeypatch)
    store = MemoryStore([OrderView(ORDER, "ozon", "123-1", "awaiting", WHEN)])
    with respx.mock:
        route = respx.post(url__regex=r".*").mock(return_value=httpx.Response(500))
        with pytest.raises(RuntimeError, match="учётных данных"):
            await sync_orders(FakeRedis(None), store, clients_from_env())
        assert route.called is False


@pytest.mark.asyncio
async def test_price_check_reports_only_drops() -> None:
    result = await collect_price_drops(
        FakeRedis("0"),
        {"ozon": FakeOzon(price="80")},
        [
            PriceWatch("ozon", "sku-a", Decimal("100")),
            PriceWatch("ozon", "sku-b", Decimal("80")),
        ],
    )
    assert result == PriceDropList(
        game_mode="0",
        deferred=False,
        checked=2,
        drops=[
            PriceDrop(
                platform="ozon",
                product_id="sku-a",
                last_price=Decimal("100"),
                current_price=Decimal("80"),
                drop=Decimal("20"),
            )
        ],
    )


@pytest.mark.asyncio
async def test_ozon_request_hides_the_key_on_http_error() -> None:
    client = OzonClient("client", "ozon-key")
    with respx.mock:
        respx.post("https://api-seller.ozon.ru/v3/posting/fbs/get").mock(
            return_value=httpx.Response(401, json={"message": "ozon-key"})
        )
        with pytest.raises(RuntimeError, match="HTTP 401") as caught:
            await client.order_update("123-1")
    assert "ozon-key" not in str(caught.value)


@pytest.mark.asyncio
async def test_ozon_and_wildberries_parse_mocked_payloads() -> None:
    with respx.mock:
        ozon = respx.post("https://api-seller.ozon.ru/v5/product/info/prices").mock(
            return_value=httpx.Response(
                200,
                json={"items": [{"price": {"price": "90.00"}}]},
            )
        )
        wildberries = respx.get(
            "https://discounts-prices-api.wildberries.ru/api/v2/list/goods/filter"
        ).mock(
            return_value=httpx.Response(
                200,
                json={"data": {"listGoods": [{"sizes": [{"price": 70}]}]}},
            )
        )
        ozon_price = await OzonClient("client", "ozon-key").current_price("sku-1")
        wb_price = await WildberriesClient("wb-token").current_price("1001")
    assert ozon.calls[0].request.headers["Api-Key"] == "ozon-key"
    assert ozon.calls[0].request.headers["Client-Id"] == "client"
    assert wildberries.calls[0].request.headers["Authorization"] == "wb-token"
    assert ozon_price == Decimal("90.00")
    assert wb_price == Decimal("70")


@pytest.mark.asyncio
async def test_partial_ozon_config_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear(monkeypatch)
    monkeypatch.setenv("OZON_CLIENT_ID", "only-id")
    with pytest.raises(RuntimeError, match="OZON_API_KEY"):
        clients_from_env()


@pytest.mark.asyncio
async def test_lifespan_builds_runtime_without_a_query(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://personal_os:secret@postgres:5432/personal_os",
    )
    async with lifespan(mcp) as state:
        assert state["runtime"].store is not None


@pytest.mark.asyncio
async def test_tools_are_the_named_ones() -> None:
    tools = await mcp.list_tools()
    assert [tool.name for tool in tools] == ["sync_order_statuses", "check_price_drops"]
