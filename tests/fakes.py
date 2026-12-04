"""Подмены LLM, Redis и сессии для тестов без внешних сервисов."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

from core.agent.llm import LlmClient, TurnEvent


class ScriptedLlm:
    def __init__(self, turns: list[list[TurnEvent]]) -> None:
        self.turns = turns
        self.calls = 0

    async def stream_turn(
        self,
        messages: list[dict[str, object]],
        tools: list[dict[str, object]],
    ) -> AsyncIterator[TurnEvent]:
        del messages, tools
        events = self.turns[self.calls]
        self.calls += 1
        for event in events:
            yield event


class MemoryRedis:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = {} if values is None else values

    async def get(self, name: str) -> str | None:
        return self.values.get(name)


class MemoryResult:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def all(self) -> list[object]:
        return list(self._rows)


class MemorySession:
    def __init__(self) -> None:
        self.by_model: dict[type[Any], list[object]] = {}
        self.added: list[object] = []

    def add(self, instance: object) -> None:
        self.added.append(instance)

    async def commit(self) -> None:
        return None

    async def scalars(self, statement: object) -> MemoryResult:
        entity = _entity(statement)
        rows = self.by_model.get(entity, []) if entity is not None else []
        return MemoryResult(rows)


def _entity(statement: object) -> type[Any] | None:
    descriptions = getattr(statement, "column_descriptions", None)
    if not isinstance(descriptions, list) or not descriptions:
        return None
    first = descriptions[0]
    if not isinstance(first, dict):
        return None
    found = first.get("entity")
    if isinstance(found, type):
        return found
    return None


@asynccontextmanager
async def memory_scope(session: MemorySession) -> AsyncIterator[MemorySession]:
    yield session


def session_factory(
    session: MemorySession,
) -> Any:
    def open_session() -> AbstractAsyncContextManager[MemorySession]:
        return memory_scope(session)

    return open_session


def as_llm(llm: ScriptedLlm) -> LlmClient:
    return llm
