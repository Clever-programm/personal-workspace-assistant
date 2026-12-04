"""Эталон FastMCP-сервера. Новый домен — копия этого каталога в ``mcp_servers/``.

Подключения: PostgreSQL 16 через SQLAlchemy 2.0 + asyncpg и Redis.
Перед фоновой работой читается ключ ``GAME_MODE``. При значении ``1``
работа откладывается и база не открывается. Образ копирует только
``server.py`` и ``schemas.py``, поэтому модуль не импортирует ``core/``.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, Protocol

from fastmcp import FastMCP
from fastmcp.server.context import Context
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from schemas import GameModeReading, TemplateStatus

GAME_MODE_KEY = "GAME_MODE"
_ASYNCPG_PREFIX = "postgresql+asyncpg://"
_DEFAULT_REDIS_URL = "redis://redis:6379/0"


class RedisReader(Protocol):
    """Минимум клиента Redis с ``decode_responses``: чтение одного ключа."""

    async def get(self, name: str) -> str | None: ...


class Runtime:
    """Клиенты, которые lifespan отдаёт инструменту."""

    def __init__(
        self,
        redis: RedisReader,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.redis = redis
        self.session_factory = session_factory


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


async def postgres_reachable(session: AsyncSession) -> bool:
    """Соединение живое. Запрос не читает таблицы из ERD."""

    result = await session.execute(text("SELECT 1"))
    value: object = result.scalar_one()
    return value == 1


async def collect_status(
    redis: RedisReader,
    ping: Callable[[], Awaitable[bool]],
) -> TemplateStatus:
    """Сначала ``GAME_MODE``. При ``1`` фоновая работа откладывается, PostgreSQL не трогается."""

    raw = await redis.get(GAME_MODE_KEY)
    reading = read_game_mode(raw)
    if reading.active:
        return TemplateStatus(game_mode=reading.value, deferred=True, postgres_ok=None)
    ok = await ping()
    return TemplateStatus(game_mode=reading.value, deferred=False, postgres_ok=ok)


def _ping(factory: async_sessionmaker[AsyncSession]) -> Callable[[], Awaitable[bool]]:
    async def ping() -> bool:
        async with factory() as session:
            return await postgres_reachable(session)

    return ping


@asynccontextmanager
async def lifespan(_server: FastMCP[Any]) -> AsyncIterator[dict[str, Any]]:
    database_url = os.environ.get("DATABASE_URL", "")
    engine = open_engine(database_url)
    redis = AsyncRedisReader(open_redis(redis_url_from_env()))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield {"runtime": Runtime(redis, factory)}
    finally:
        await redis.aclose()
        await engine.dispose()


mcp: FastMCP[Any] = FastMCP("template", lifespan=lifespan)


def _runtime(ctx: Context) -> Runtime:
    found: object = ctx.lifespan_context.get("runtime")
    if isinstance(found, Runtime):
        return found
    msg = "PostgreSQL и Redis не подключены"
    raise RuntimeError(msg)


@mcp.tool
async def template_status(ctx: Context) -> TemplateStatus:
    """Проверяет GAME_MODE и, если игры нет, доступность PostgreSQL (SELECT 1)."""

    runtime = _runtime(ctx)
    return await collect_status(runtime.redis, _ping(runtime.session_factory))


if __name__ == "__main__":
    mcp.run()
