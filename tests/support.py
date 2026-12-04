"""Сборка приложения с пустым lifespan, чтобы тесты не открывали Postgres и Redis."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pyotp
from core.agent.mcp_client import McpSseHub
from core.main import create_app
from core.runtime import TurnRuntime
from core.settings import Settings
from fastapi import FastAPI

from tests.fakes import MemoryRedis, MemorySession, ScriptedLlm, as_llm, session_factory


@asynccontextmanager
async def noop_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    yield


def make_settings(**overrides: str) -> Settings:
    secret = overrides.pop("totp_secret", pyotp.random_base32())
    values: dict[str, str] = {
        "database_url": "postgresql+asyncpg://personal_os:secret@localhost:5432/personal_os",
        "redis_url": "redis://localhost:6379/0",
        "qdrant_url": "http://localhost:6333",
        "ollama_base_url": "http://localhost:11434",
        "jwt_secret": "test-jwt-secret-with-enough-length",
        "ollama_model": "test-model",
        "mcp_sse_urls": "",
        "auth_password": "test-password",
        "totp_secret": secret,
    }
    values.update(overrides)
    return Settings(**values)


def make_app(
    settings: Settings,
    *,
    llm: ScriptedLlm | None = None,
    redis: MemoryRedis | None = None,
    session: MemorySession | None = None,
    model_ready: bool = True,
) -> FastAPI:
    application = create_app(settings, lifespan_handler=noop_lifespan)
    store = session if session is not None else MemorySession()
    scripted = llm if llm is not None else ScriptedLlm([])
    application.state.runtime = TurnRuntime(
        llm=as_llm(scripted),
        redis=redis if redis is not None else MemoryRedis(),
        hub=McpSseHub([]),
        model_ready=model_ready,
    )
    application.state.session_factory = session_factory(store)
    application.state.memory_session = store
    return application
