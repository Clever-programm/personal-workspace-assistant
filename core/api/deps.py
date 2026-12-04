"""Зависимости FastAPI: настройки, JWT scope=access, сессия PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Protocol, cast

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from core.auth import TokenError, decode_scope
from core.settings import Settings

_bearer = HTTPBearer(auto_error=False)


class DbSession(Protocol):
    def add(self, instance: object) -> None:
        """Добавить объект в транзакцию."""

    async def commit(self) -> None:
        """Зафиксировать транзакцию."""

    async def scalars(self, statement: object) -> Any:
        """Результат SELECT, у которого есть метод all()."""


def get_settings(request: Request) -> Settings:
    settings = cast(Settings, request.app.state.settings)
    return settings


async def require_access(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> None:
    settings = get_settings(request)
    if credentials is None or settings.jwt_secret == "":
        raise HTTPException(status_code=401, detail="Требуется access-токен")
    try:
        decode_scope(settings.jwt_secret, credentials.credentials, "access")
    except TokenError:
        raise HTTPException(status_code=401, detail="Требуется access-токен") from None


async def get_session(request: Request) -> AsyncIterator[DbSession]:
    factory = request.app.state.session_factory
    async with factory() as session:
        yield cast(DbSession, session)
