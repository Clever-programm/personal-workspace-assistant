"""Адреса локального ядра. В compose их нет: TUI запускается на хосте."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class CliConfig:
    core_http: str
    core_ws: str
    redis_url: str


def load_cli_config() -> CliConfig:
    core_http = os.environ.get("CORE_HTTP_URL", "http://127.0.0.1:8000").rstrip("/")
    core_ws = os.environ.get("CORE_WS_URL", "ws://127.0.0.1:8000/ws/chat")
    redis_url = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
    return CliConfig(core_http=core_http, core_ws=core_ws, redis_url=redis_url)
