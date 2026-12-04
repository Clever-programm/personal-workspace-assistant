"""Строки журнала TUI. GAME_MODE сюда не входит: его читают из Redis отдельно."""

from __future__ import annotations

import json


def format_game_mode(value: str | None, *, available: bool) -> str:
    if not available:
        return "GAME_MODE=недоступен"
    shown = value if value is not None else ""
    return f"GAME_MODE={shown}"


def format_event(event: object) -> str | None:
    if not isinstance(event, dict):
        return None
    kind = event.get("type")
    if kind in {"speech_chunk", "text_tail"}:
        text = event.get("text")
        return text if isinstance(text, str) else None
    if kind == "tool_call":
        name = event.get("name")
        if not isinstance(name, str):
            return None
        rendered = json.dumps(event.get("arguments"), ensure_ascii=False)
        return f"MCP {name} {rendered}"
    if kind == "tool_result":
        name = event.get("name")
        text = event.get("text")
        if isinstance(name, str) and isinstance(text, str):
            return f"MCP {name} :: {text}"
        return None
    if kind == "error":
        detail = event.get("detail")
        if isinstance(detail, str):
            return f"ошибка: {detail}"
        return "ошибка"
    return None
