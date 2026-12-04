"""События WebSocket /ws/chat.

speech_chunk — только законченное предложение. Хвост без «.», «!» или «?»
уходит отдельным text_tail и в message_done, но не как speech_chunk.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from core.db.models import JSONValue


class PromptMessage(BaseModel):
    type: Literal["prompt"] = "prompt"
    text: str = Field(min_length=1)
    interface: Literal["mobile_ws", "cli", "cron"] = "mobile_ws"


class SpeechChunk(BaseModel):
    type: Literal["speech_chunk"] = "speech_chunk"
    text: str


class TextTail(BaseModel):
    type: Literal["text_tail"] = "text_tail"
    text: str


class ToolCallEvent(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    name: str
    arguments: dict[str, JSONValue]


class ToolResultEvent(BaseModel):
    type: Literal["tool_result"] = "tool_result"
    name: str
    text: str


class MessageDone(BaseModel):
    type: Literal["message_done"] = "message_done"
    text: str


class ErrorEvent(BaseModel):
    type: Literal["error"] = "error"
    detail: str
