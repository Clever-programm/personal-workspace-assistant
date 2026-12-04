"""Подключение к внешним MCP-серверам по SSE. В core нет парсеров сайтов и Playwright."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.types import CallToolResult, ContentBlock

from core.db.models import JSONValue

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")


@dataclass(frozen=True)
class ToolSpec:
    public_name: str
    description: str
    parameters: dict[str, object]


class ToolCaller(Protocol):
    async def call(self, name: str, arguments: dict[str, JSONValue]) -> str:
        """Вызов инструмента по имени, которое видит модель."""


def parse_sse_urls(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def expose_name(url: str, tool_name: str, *, shared: bool) -> str:
    if not shared and _NAME.fullmatch(tool_name):
        return tool_name
    host = urlsplit(url).netloc or "mcp"
    slug = re.sub(r"[^A-Za-z0-9_-]", "_", host) or "mcp"
    combined = re.sub(r"[^A-Za-z0-9_-]", "_", f"{slug}__{tool_name}")
    if not combined or not combined[0].isalpha() and combined[0] != "_":
        combined = f"tool_{combined}"
    return combined[:64]


def openai_tool(spec: ToolSpec) -> dict[str, object]:
    parameters = spec.parameters or {"type": "object", "properties": {}}
    return {
        "type": "function",
        "function": {
            "name": spec.public_name,
            "description": spec.description,
            "parameters": parameters,
        },
    }


def render_tool_result(result: CallToolResult) -> str:
    parts: list[str] = []
    for block in result.content:
        text = _block_text(block)
        if text:
            parts.append(text)
    body = "\n".join(parts)
    if not body and result.structured_content is not None:
        body = json.dumps(result.structured_content, ensure_ascii=False, default=str)
    if result.is_error:
        return f"ERROR: {body}" if body else "ERROR"
    return body


def _block_text(block: ContentBlock) -> str:
    text = getattr(block, "text", None)
    if isinstance(text, str):
        return text
    block_type = getattr(block, "type", "content")
    if isinstance(block_type, str):
        return f"[{block_type}]"
    return "[content]"


class PreparedTools:
    def __init__(self, routes: dict[str, tuple[str, str]]) -> None:
        self._routes = routes

    async def call(self, name: str, arguments: dict[str, JSONValue]) -> str:
        route = self._routes.get(name)
        if route is None:
            return f"Инструмент {name} не найден"
        url, original = route
        result = await _use_session(url, lambda session: session.call_tool(original, arguments))
        if not isinstance(result, CallToolResult):
            return "MCP вернул ответ без результата инструмента"
        return render_tool_result(result)


class McpSseHub:
    def __init__(self, urls: list[str]) -> None:
        self._urls = urls

    async def prepare(self) -> tuple[PreparedTools, list[ToolSpec], list[str]]:
        counts: dict[str, int] = {}
        discovered: list[tuple[str, str, str, dict[str, object]]] = []
        errors: list[str] = []
        for url in self._urls:
            try:
                listed = await _use_session(url, lambda session: session.list_tools())
            except Exception as exc:
                errors.append(f"MCP SSE {url}: {exc}")
                continue
            for tool in listed.tools:
                counts[tool.name] = counts.get(tool.name, 0) + 1
                schema = tool.input_schema if isinstance(tool.input_schema, dict) else {}
                discovered.append((url, tool.name, tool.description or "", schema))
        routes: dict[str, tuple[str, str]] = {}
        specs: list[ToolSpec] = []
        used: set[str] = set()
        for url, name, description, schema in discovered:
            public = expose_name(url, name, shared=counts.get(name, 0) > 1)
            public = _unique(public, used)
            used.add(public)
            routes[public] = (url, name)
            specs.append(ToolSpec(public_name=public, description=description, parameters=schema))
        return PreparedTools(routes), specs, errors


def _unique(name: str, used: set[str]) -> str:
    if name not in used:
        return name
    index = 2
    while True:
        suffix = f"_{index}"
        trimmed = f"{name[: 64 - len(suffix)]}{suffix}"
        if trimmed not in used:
            return trimmed
        index += 1


async def _use_session[T](
    url: str,
    action: Callable[[ClientSession], Awaitable[T]],
) -> T:
    async with sse_client(url, timeout=10, sse_read_timeout=60) as streams:
        read, write = streams
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await action(session)
