import pytest
from core.agent.graph import GAME_MODE_TEXT, TOOL_LIMIT_TEXT, TurnHooks, run_turn
from core.agent.llm import TokenEvent, ToolCall, ToolReady
from core.db.models import JSONValue
from core.game_mode import game_mode_enabled

from tests.fakes import MemoryRedis, ScriptedLlm, as_llm


class MemoryCaller:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, JSONValue]]] = []

    async def call(self, name: str, arguments: dict[str, JSONValue]) -> str:
        self.calls.append((name, arguments))
        return "ok"


def _hooks() -> TurnHooks:
    async def on_token(_token: str) -> None:
        return None

    async def on_tool(_name: str, _arguments: dict[str, JSONValue]) -> None:
        return None

    async def on_result(_name: str, _text: str) -> None:
        return None

    return TurnHooks(on_token=on_token, on_tool_call=on_tool, on_tool_result=on_result)


@pytest.mark.asyncio
async def test_game_mode_does_not_call_the_model() -> None:
    llm = ScriptedLlm([])
    result = await run_turn(
        llm=as_llm(llm),
        caller=MemoryCaller(),
        redis=MemoryRedis({"GAME_MODE": "1"}),
        tools=[],
        prompt="привет",
        hooks=_hooks(),
    )
    assert result.paused is True
    assert result.text == GAME_MODE_TEXT
    assert llm.calls == 0
    assert game_mode_enabled("0") is False
    assert game_mode_enabled(None) is False


@pytest.mark.asyncio
async def test_tool_call_is_routed_then_the_model_answers() -> None:
    llm = ScriptedLlm(
        [
            [
                ToolReady(
                    ToolCall(id="c1", name="list_issues", arguments={"state": "opened"}),
                )
            ],
            [TokenEvent("Готово.")],
        ]
    )
    caller = MemoryCaller()
    result = await run_turn(
        llm=as_llm(llm),
        caller=caller,
        redis=MemoryRedis({"GAME_MODE": "0"}),
        tools=[{"type": "function", "function": {"name": "list_issues", "parameters": {}}}],
        prompt="какие задачи",
        hooks=_hooks(),
    )
    assert caller.calls == [("list_issues", {"state": "opened"})]
    assert result.text == "Готово."
    assert result.tool_log == [("list_issues", {"state": "opened"})]
    assert llm.calls == 2


@pytest.mark.asyncio
async def test_tool_loop_stops_after_the_model_call_cap() -> None:
    call = ToolReady(ToolCall(id="c1", name="list_issues", arguments={}))
    llm = ScriptedLlm([[call] for _ in range(8)])
    caller = MemoryCaller()
    result = await run_turn(
        llm=as_llm(llm),
        caller=caller,
        redis=MemoryRedis(),
        tools=[],
        prompt="крути",
        hooks=_hooks(),
    )
    assert llm.calls == 8
    assert len(caller.calls) == 8
    assert result.text == TOOL_LIMIT_TEXT
