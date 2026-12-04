"""Поток чата через OpenAI-совместимый API Ollama (OLLAMA_BASE_URL + /v1)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol, cast

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionChunk
from openai.types.chat.chat_completion_chunk import ChoiceDeltaToolCall

from core.db.models import JSONValue
from core.settings import Settings


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, JSONValue]
    invalid_arguments: bool = False


@dataclass(frozen=True)
class TokenEvent:
    text: str


@dataclass(frozen=True)
class ToolReady:
    call: ToolCall


TurnEvent = TokenEvent | ToolReady


class LlmClient(Protocol):
    def stream_turn(
        self,
        messages: list[dict[str, object]],
        tools: list[dict[str, object]],
    ) -> AsyncIterator[TurnEvent]:
        """Стримит текст и собранные вызовы инструментов одного хода модели."""


def openai_base_url(ollama_base_url: str) -> str:
    base = ollama_base_url.rstrip("/")
    if base.endswith("/v1"):
        return base
    return f"{base}/v1"


def _is_json(value: object) -> bool:
    if value is None or isinstance(value, (bool, int, float, str)):
        return True
    if isinstance(value, list):
        return all(_is_json(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _is_json(item) for key, item in value.items())
    return False


def _arguments(raw: str) -> tuple[dict[str, JSONValue], bool]:
    if raw.strip() == "":
        return {}, False
    try:
        parsed: object = json.loads(raw)
    except json.JSONDecodeError:
        return {}, True
    if not isinstance(parsed, dict) or not _is_json(parsed):
        return {}, True
    arguments: dict[str, JSONValue] = {}
    for key, item in parsed.items():
        if not isinstance(key, str):
            return {}, True
        arguments[key] = item
    return arguments, False


async def events_from_chunks(
    chunks: AsyncIterator[ChatCompletionChunk],
) -> AsyncIterator[TurnEvent]:
    """Склеивает tool_calls из дельт OpenAI и отдаёт текстовые дельты как есть."""

    names: dict[int, str] = {}
    ids: dict[int, str] = {}
    arguments: dict[int, list[str]] = {}
    async for chunk in chunks:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if delta.content:
            yield TokenEvent(delta.content)
        if not delta.tool_calls:
            continue
        for tool_call in delta.tool_calls:
            _absorb_tool_delta(tool_call, names, ids, arguments)
    for index in sorted(set(names) | set(ids) | set(arguments)):
        raw = "".join(arguments.get(index, []))
        parsed, invalid = _arguments(raw)
        call_id = ids.get(index) or f"call_{index}"
        name = names.get(index) or ""
        yield ToolReady(
            ToolCall(
                id=call_id,
                name=name,
                arguments=parsed,
                invalid_arguments=invalid,
            )
        )


def _absorb_tool_delta(
    tool_call: ChoiceDeltaToolCall,
    names: dict[int, str],
    ids: dict[int, str],
    arguments: dict[int, list[str]],
) -> None:
    index = tool_call.index
    if tool_call.id:
        ids[index] = tool_call.id
    function = tool_call.function
    if function is None:
        return
    if function.name:
        names[index] = names.get(index, "") + function.name
    if function.arguments:
        arguments.setdefault(index, []).append(function.arguments)


class OpenAICompatibleLlm:
    """Клиент Ollama. Ключ «ollama» SDK обязателен и сервером игнорируется."""

    def __init__(self, settings: Settings) -> None:
        self._model = settings.ollama_model
        self._client = AsyncOpenAI(
            base_url=openai_base_url(settings.ollama_base_url),
            api_key="ollama",
            timeout=120.0,
        )

    async def stream_turn(
        self,
        messages: list[dict[str, object]],
        tools: list[dict[str, object]],
    ) -> AsyncIterator[TurnEvent]:
        request: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "stream": True,
        }
        if tools:
            request["tools"] = tools
        create = cast(Any, self._client.chat.completions.create)
        stream = cast(AsyncIterator[ChatCompletionChunk], await create(**request))
        async for event in events_from_chunks(stream):
            yield event
