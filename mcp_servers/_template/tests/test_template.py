from __future__ import annotations

import pytest

from schemas import GameModeReading, TemplateStatus
from server import (
    GAME_MODE_KEY,
    Runtime,
    collect_status,
    game_mode_active,
    lifespan,
    mcp,
    postgres_reachable,
    read_game_mode,
    require_database_url,
)


class FakeRedis:
    def __init__(self, value: str | None) -> None:
        self.value = value
        self.keys: list[str] = []

    async def get(self, name: str) -> str | None:
        self.keys.append(name)
        return self.value


class FakeResult:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one(self) -> object:
        return self._value


class FakeSession:
    def __init__(self, value: object) -> None:
        self.value = value
        self.sql: list[str] = []

    async def execute(self, statement: object) -> FakeResult:
        self.sql.append(str(statement))
        return FakeResult(self.value)


def test_game_mode_is_active_only_for_one() -> None:
    assert game_mode_active("1") is True
    assert game_mode_active("0") is False
    assert game_mode_active(None) is False
    assert game_mode_active("true") is False
    reading = read_game_mode("1")
    assert reading == GameModeReading(value="1", active=True)


def test_database_url_requires_asyncpg() -> None:
    url = "postgresql+asyncpg://personal_os:secret@postgres:5432/personal_os"
    assert require_database_url(f"  {url}  ") == url
    with pytest.raises(RuntimeError, match="is not set"):
        require_database_url("  ")
    with pytest.raises(RuntimeError, match="postgresql\\+asyncpg"):
        require_database_url("postgresql://personal_os:secret@postgres:5432/personal_os")


@pytest.mark.asyncio
async def test_game_mode_defers_and_does_not_touch_postgres() -> None:
    redis = FakeRedis("1")
    calls = 0

    async def ping() -> bool:
        nonlocal calls
        calls += 1
        return True

    status = await collect_status(redis, ping)
    assert status == TemplateStatus(game_mode="1", deferred=True, postgres_ok=None)
    assert redis.keys == [GAME_MODE_KEY]
    assert calls == 0


@pytest.mark.asyncio
async def test_idle_mode_pings_postgres() -> None:
    redis = FakeRedis(None)

    async def ping() -> bool:
        return True

    status = await collect_status(redis, ping)
    assert status == TemplateStatus(game_mode=None, deferred=False, postgres_ok=True)


@pytest.mark.asyncio
async def test_select_one_is_the_only_postgres_statement() -> None:
    session = FakeSession(1)
    ok = await postgres_reachable(session)  # type: ignore[arg-type]
    assert ok is True
    assert session.sql == ["SELECT 1"]
    assert await postgres_reachable(FakeSession(0)) is False  # type: ignore[arg-type]


def test_template_status_rejects_unknown_fields() -> None:
    with pytest.raises(ValueError):
        TemplateStatus.model_validate(
            {"game_mode": "0", "deferred": False, "postgres_ok": True, "extra": 1}
        )


@pytest.mark.asyncio
async def test_lifespan_builds_runtime_without_a_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://personal_os:secret@postgres:5432/personal_os",
    )
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    async with lifespan(mcp) as state:
        runtime = state["runtime"]
        assert isinstance(runtime, Runtime)


@pytest.mark.asyncio
async def test_template_tool_is_registered() -> None:
    tools = await mcp.list_tools()
    names = [tool.name for tool in tools]
    assert names == ["template_status"]
