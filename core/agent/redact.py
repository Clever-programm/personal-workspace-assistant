"""Маскировка полей is_sensitive перед записью в AGENT_LOGS (AGENTS.md §1.4)."""

from __future__ import annotations

from core.db.models import JSONValue

REDACTED = "***REDACTED***"


def redact_for_log(value: JSONValue) -> JSONValue:
    if isinstance(value, dict):
        if value.get("is_sensitive") is True:
            hidden: dict[str, JSONValue] = {}
            for key, item in value.items():
                hidden[key] = True if key == "is_sensitive" else REDACTED
            return hidden
        return {
            key: REDACTED if key == "encrypted_payload" else redact_for_log(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_for_log(item) for item in value]
    return value
