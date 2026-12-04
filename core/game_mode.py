"""Ключ Redis, который выставляет Game Mode Watchdog (SPEC.md §5)."""

from __future__ import annotations

from typing import Any

GAME_MODE_KEY = "GAME_MODE"


def game_mode_enabled(value: str | None) -> bool:
    """Активен только при значении ``1``. ``0`` и отсутствие ключа — обычный режим."""

    return value == "1"


class RedisGameMode:
    """Чтение GAME_MODE. Клиент Redis передаётся с decode_responses."""

    def __init__(self, client: Any) -> None:
        self._client = client

    async def get(self, name: str) -> str | None:
        value: object = await self._client.get(name)
        if isinstance(value, str) or value is None:
            return value
        return None
