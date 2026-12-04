from collections.abc import AsyncIterator

import pytest
from core.agent.llm import TokenEvent, ToolReady, events_from_chunks, openai_base_url
from openai.types.chat import ChatCompletionChunk
from openai.types.chat.chat_completion_chunk import Choice, ChoiceDelta, ChoiceDeltaToolCall
from openai.types.chat.chat_completion_chunk import ChoiceDeltaToolCallFunction as FunctionDelta


def _chunk(
    content: str | None = None,
    tool_calls: list[ChoiceDeltaToolCall] | None = None,
) -> ChatCompletionChunk:
    return ChatCompletionChunk(
        id="chunk",
        created=0,
        model="m",
        object="chat.completion.chunk",
        choices=[Choice(index=0, delta=ChoiceDelta(content=content, tool_calls=tool_calls))],
    )


async def _chunks(*items: ChatCompletionChunk) -> AsyncIterator[ChatCompletionChunk]:
    for item in items:
        yield item


@pytest.mark.asyncio
async def test_stream_splits_text_and_assembles_tool_arguments() -> None:
    stream = _chunks(
        _chunk(content="Смотрю. "),
        _chunk(
            tool_calls=[
                ChoiceDeltaToolCall(
                    index=0,
                    id="call_1",
                    function=FunctionDelta(name="list_issues", arguments='{"state":'),
                )
            ]
        ),
        _chunk(
            tool_calls=[
                ChoiceDeltaToolCall(
                    index=0,
                    function=FunctionDelta(arguments='"opened"}'),
                )
            ]
        ),
    )
    events = [event async for event in events_from_chunks(stream)]
    assert events[0] == TokenEvent("Смотрю. ")
    assert isinstance(events[1], ToolReady)
    assert events[1].call.name == "list_issues"
    assert events[1].call.arguments == {"state": "opened"}
    assert events[1].call.invalid_arguments is False


def test_openai_base_url_appends_v1_once() -> None:
    assert openai_base_url("http://ollama:11434") == "http://ollama:11434/v1"
    assert openai_base_url("http://ollama:11434/v1/") == "http://ollama:11434/v1"
