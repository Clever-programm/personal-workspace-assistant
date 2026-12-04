"""Запись AGENT_LOGS. Чувствительные аргументы маскируются до COMMIT."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from core.agent.redact import redact_for_log
from core.api.deps import DbSession
from core.db.models import AgentLog, JSONValue

InterfaceName = Literal["mobile_ws", "cli", "cron"]


async def persist_turn(
    session: DbSession,
    *,
    interface: InterfaceName,
    prompt: str,
    response: str,
    elapsed_ms: int,
    tool_log: list[tuple[str, dict[str, JSONValue]]],
) -> None:
    created_at = datetime.now(UTC)
    rows = tool_log or [("", {})]
    for name, arguments in rows:
        redacted = redact_for_log(arguments)
        stored = redacted if isinstance(redacted, dict) else {"value": redacted}
        session.add(
            AgentLog(
                interface=interface,
                user_prompt=prompt,
                mcp_tool_called=name,
                tool_args=stored,
                agent_response=response,
                execution_time_ms=elapsed_ms,
                created_at=created_at,
            )
        )
    await session.commit()
