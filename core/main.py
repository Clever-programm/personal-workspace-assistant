"""ASGI-точка Core: аутентификация, дашборды и /ws/chat."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI
from redis.asyncio import Redis

from core.agent.llm import OpenAICompatibleLlm
from core.agent.mcp_client import McpSseHub, parse_sse_urls
from core.api.auth import router as auth_router
from core.api.dashboard import router as dashboard_router
from core.api.ws import router as ws_router
from core.db.session import create_db_engine, create_session_factory
from core.game_mode import RedisGameMode
from core.runtime import TurnRuntime
from core.settings import Settings, load_settings

Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    if not settings.database_url.startswith("postgresql+asyncpg://"):
        message = "DATABASE_URL must use the postgresql+asyncpg driver"
        raise RuntimeError(message)
    engine = create_db_engine(settings.database_url)
    app.state.session_factory = create_session_factory(engine)
    client = Redis.from_url(settings.redis_url, decode_responses=True)
    app.state.redis = client
    app.state.qdrant_url = settings.qdrant_url
    app.state.runtime = TurnRuntime(
        llm=OpenAICompatibleLlm(settings),
        redis=RedisGameMode(client),
        hub=McpSseHub(parse_sse_urls(settings.mcp_sse_urls)),
        model_ready=settings.ollama_model != "",
    )
    try:
        yield
    finally:
        await client.aclose()
        await engine.dispose()


def create_app(
    settings: Settings | None = None, lifespan_handler: Lifespan | None = None
) -> FastAPI:
    application = FastAPI(title="Personal OS Core", lifespan=lifespan_handler or lifespan)
    application.state.settings = settings if settings is not None else load_settings()
    application.include_router(auth_router)
    application.include_router(dashboard_router)
    application.include_router(ws_router)
    return application


app = create_app()
