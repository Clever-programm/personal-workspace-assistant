"""LangGraph: ход модели, затем инструменты MCP, пока модель не ответит текстом.

При GAME_MODE=1 граф не вызывает Ollama, чтобы не поднимать модель обратно в VRAM.
Выгрузка (keep_alive: 0) остаётся за watchdog из SPEC.md §5.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol, cast

from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from core.agent.llm import LlmClient, TokenEvent, ToolCall, ToolReady
from core.agent.mcp_client import ToolCaller
from core.db.models import JSONValue
from core.game_mode import GAME_MODE_KEY, game_mode_enabled

MAX_MODEL_CALLS = 8
GAME_MODE_TEXT = "Режим игры включён, локальная модель не загружается."
TOOL_LIMIT_TEXT = "Превышен предел вызовов инструментов."
SYSTEM_PROMPT = (
    "Ты оркестратор Personal OS. Отвечай на языке пользователя. "
    "Внешние данные получай только инструментами MCP и не выдумывай их результаты. "
    "Отправку форм во внешний веб выполняет mcp-browser-agent и только после "
    "подтверждения пользователя."
)

TokenHook = Callable[[str], Awaitable[None]]
ToolHook = Callable[[str, dict[str, JSONValue]], Awaitable[None]]
ResultHook = Callable[[str, str], Awaitable[None]]


class GameModeReader(Protocol):
    async def get(self, name: str) -> str | None:
        """Значение ключа Redis или None, если ключа нет."""


@dataclass
class Msg:
    role: Literal["system", "user", "assistant", "tool"]
    content: str
    tool_calls: list[ToolCall]
    tool_call_id: str = ""

    def __init__(
        self,
        role: Literal["system", "user", "assistant", "tool"],
        content: str,
        tool_calls: list[ToolCall] | None = None,
        tool_call_id: str = "",
    ) -> None:
        self.role = role
        self.content = content
        self.tool_calls = [] if tool_calls is None else tool_calls
        self.tool_call_id = tool_call_id


class GraphState(TypedDict):
    messages: list[Msg]
    steps: int
    paused: bool


@dataclass
class TurnHooks:
    on_token: TokenHook
    on_tool_call: ToolHook
    on_tool_result: ResultHook


@dataclass
class TurnContext:
    llm: LlmClient
    caller: ToolCaller
    redis: GameModeReader
    hooks: TurnHooks
    tool_log: list[tuple[str, dict[str, JSONValue]]]
    openai_tools: list[dict[str, object]]


@dataclass(frozen=True)
class TurnResult:
    text: str
    tool_log: list[tuple[str, dict[str, JSONValue]]]
    paused: bool


def to_openai_messages(messages: list[Msg]) -> list[dict[str, object]]:
    payload: list[dict[str, object]] = []
    for message in messages:
        if message.role == "assistant" and message.tool_calls:
            payload.append(
                {
                    "role": "assistant",
                    "content": message.content,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": json.dumps(call.arguments, ensure_ascii=False),
                            },
                        }
                        for call in message.tool_calls
                    ],
                }
            )
            continue
        if message.role == "tool":
            payload.append(
                {
                    "role": "tool",
                    "tool_call_id": message.tool_call_id,
                    "content": message.content,
                }
            )
            continue
        payload.append({"role": message.role, "content": message.content})
    return payload


def build_graph(ctx: TurnContext) -> object:
    async def guard(state: GraphState) -> dict[str, object]:
        mode = await ctx.redis.get(GAME_MODE_KEY)
        if not game_mode_enabled(mode):
            return {"paused": False}
        await ctx.hooks.on_token(GAME_MODE_TEXT)
        messages = list(state["messages"])
        messages.append(Msg("assistant", GAME_MODE_TEXT))
        return {"messages": messages, "paused": True}

    async def agent(state: GraphState) -> dict[str, object]:
        steps = state["steps"] + 1
        messages = list(state["messages"])
        if steps > MAX_MODEL_CALLS:
            await ctx.hooks.on_token(TOOL_LIMIT_TEXT)
            messages.append(Msg("assistant", TOOL_LIMIT_TEXT))
            return {"messages": messages, "steps": steps}
        parts: list[str] = []
        calls: list[ToolCall] = []
        async for event in ctx.llm.stream_turn(to_openai_messages(messages), ctx.openai_tools):
            if isinstance(event, TokenEvent):
                parts.append(event.text)
                await ctx.hooks.on_token(event.text)
                continue
            if isinstance(event, ToolReady):
                calls.append(event.call)
        messages.append(Msg("assistant", "".join(parts), calls))
        return {"messages": messages, "steps": steps}

    async def tools(state: GraphState) -> dict[str, object]:
        messages = list(state["messages"])
        last = messages[-1]
        for call in last.tool_calls:
            await ctx.hooks.on_tool_call(call.name, call.arguments)
            ctx.tool_log.append((call.name, call.arguments))
            if call.invalid_arguments or call.name == "":
                content = "Аргументы инструмента не являются JSON-объектом."
            else:
                try:
                    content = await ctx.caller.call(call.name, call.arguments)
                except Exception as exc:
                    content = f"Ошибка MCP: {exc}"
            await ctx.hooks.on_tool_result(call.name, content)
            messages.append(Msg("tool", content, tool_call_id=call.id))
        return {"messages": messages}

    def after_guard(state: GraphState) -> Literal["agent", "end"]:
        if state["paused"]:
            return "end"
        return "agent"

    def after_agent(state: GraphState) -> Literal["tools", "end"]:
        messages = state["messages"]
        if messages and messages[-1].tool_calls:
            return "tools"
        return "end"

    graph: StateGraph[GraphState] = StateGraph(GraphState)
    graph.add_node("guard", guard)
    graph.add_node("agent", agent)
    graph.add_node("tools", tools)
    graph.add_edge(START, "guard")
    graph.add_conditional_edges("guard", after_guard, {"agent": "agent", "end": END})
    graph.add_conditional_edges("agent", after_agent, {"tools": "tools", "end": END})
    graph.add_edge("tools", "agent")
    return graph.compile()


async def run_turn(
    *,
    llm: LlmClient,
    caller: ToolCaller,
    redis: GameModeReader,
    tools: list[dict[str, object]],
    prompt: str,
    hooks: TurnHooks,
) -> TurnResult:
    tool_log: list[tuple[str, dict[str, JSONValue]]] = []
    ctx = TurnContext(
        llm=llm,
        caller=caller,
        redis=redis,
        hooks=hooks,
        tool_log=tool_log,
        openai_tools=tools,
    )
    compiled = build_graph(ctx)
    state = await compiled.ainvoke(  # type: ignore[attr-defined]
        {
            "messages": [Msg("system", SYSTEM_PROMPT), Msg("user", prompt)],
            "steps": 0,
            "paused": False,
        },
        {"recursion_limit": 40},
    )
    result = cast(dict[str, object], state)
    raw_messages = result.get("messages")
    text = ""
    if isinstance(raw_messages, list) and raw_messages:
        last = raw_messages[-1]
        if isinstance(last, Msg):
            text = last.content
    return TurnResult(text=text, tool_log=tool_log, paused=result.get("paused") is True)
