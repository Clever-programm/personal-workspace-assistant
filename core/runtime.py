"""Связка LLM, Redis и MCP, которую поднимает lifespan и использует /ws/chat."""

from __future__ import annotations

from dataclasses import dataclass

from core.agent.graph import GameModeReader
from core.agent.llm import LlmClient
from core.agent.mcp_client import McpSseHub


@dataclass
class TurnRuntime:
    llm: LlmClient
    redis: GameModeReader
    hub: McpSseHub
    model_ready: bool
