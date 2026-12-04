"""WebSocket /ws/chat: речь по предложениям и вызовы MCP по мере генерации."""

from __future__ import annotations

import logging
import time
from contextlib import suppress

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ValidationError

from core.agent.graph import TurnHooks, run_turn
from core.agent.mcp_client import PreparedTools, openai_tool
from core.agent.speech import SentenceBuffer
from core.api.logs import persist_turn
from core.auth import TokenError, decode_scope
from core.db.models import JSONValue
from core.game_mode import GAME_MODE_KEY, game_mode_enabled
from core.protocol import (
    ErrorEvent,
    MessageDone,
    PromptMessage,
    SpeechChunk,
    TextTail,
    ToolCallEvent,
    ToolResultEvent,
)
from core.runtime import TurnRuntime
from core.settings import Settings

logger = logging.getLogger(__name__)

router = APIRouter()


def _token(websocket: WebSocket) -> str | None:
    header = websocket.headers.get("authorization")
    if header:
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer" and value:
            return value
    query = websocket.query_params.get("token")
    if query:
        return query
    return None


@router.websocket("/ws/chat")
async def chat(websocket: WebSocket) -> None:
    settings = _settings(websocket)
    token = _token(websocket)
    if token is None or settings.jwt_secret == "":
        await websocket.close(code=1008)
        return
    try:
        decode_scope(settings.jwt_secret, token, "access")
    except TokenError:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    runtime = _runtime(websocket)
    while True:
        try:
            raw = await websocket.receive_text()
        except WebSocketDisconnect:
            return
        try:
            await _turn(websocket, runtime, raw)
        except WebSocketDisconnect:
            return
        except Exception:
            logger.exception("chat turn failed")
            with suppress(Exception):
                await _send(websocket, ErrorEvent(detail="Сбой обработки запроса"))


async def _turn(websocket: WebSocket, runtime: TurnRuntime, raw: str) -> None:
    try:
        prompt = PromptMessage.model_validate_json(raw)
    except ValidationError:
        await _send(websocket, ErrorEvent(detail="Ожидался JSON-запрос type=prompt"))
        return
    mode = await runtime.redis.get(GAME_MODE_KEY)
    paused = game_mode_enabled(mode)
    if not paused and not runtime.model_ready:
        await _send(websocket, ErrorEvent(detail="OLLAMA_MODEL не задан"))
        return
    started = time.perf_counter()
    buffer = SentenceBuffer()
    if paused:
        caller: PreparedTools = PreparedTools({})
        tool_defs: list[dict[str, object]] = []
    else:
        caller, specs, errors = await runtime.hub.prepare()
        tool_defs = [openai_tool(spec) for spec in specs]
        for detail in errors:
            await _send(websocket, ErrorEvent(detail=detail))

    async def on_token(token: str) -> None:
        for sentence in buffer.push(token):
            await _send(websocket, SpeechChunk(text=sentence))

    async def on_tool(name: str, arguments: dict[str, JSONValue]) -> None:
        await _send(websocket, ToolCallEvent(name=name, arguments=arguments))

    async def on_result(name: str, text: str) -> None:
        await _send(websocket, ToolResultEvent(name=name, text=text))

    result = await run_turn(
        llm=runtime.llm,
        caller=caller,
        redis=runtime.redis,
        tools=tool_defs,
        prompt=prompt.text,
        hooks=TurnHooks(on_token=on_token, on_tool_call=on_tool, on_tool_result=on_result),
    )
    tail = buffer.pending_text()
    if tail:
        await _send(websocket, TextTail(text=tail))
    await _send(websocket, MessageDone(text=buffer.text or result.text))
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    factory = websocket.app.state.session_factory
    try:
        async with factory() as session:
            await persist_turn(
                session,
                interface=prompt.interface,
                prompt=prompt.text,
                response=result.text,
                elapsed_ms=elapsed_ms,
                tool_log=result.tool_log,
            )
    except Exception:
        logger.exception("agent log write failed")
        await _send(websocket, ErrorEvent(detail="Не удалось записать AGENT_LOGS"))


def _settings(websocket: WebSocket) -> Settings:
    settings: Settings = websocket.app.state.settings
    return settings


def _runtime(websocket: WebSocket) -> TurnRuntime:
    runtime: TurnRuntime = websocket.app.state.runtime
    return runtime


async def _send(websocket: WebSocket, event: BaseModel) -> None:
    await websocket.send_json(event.model_dump())
