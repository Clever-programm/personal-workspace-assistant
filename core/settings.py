"""Настройки из переменных, которые уже задают compose и .env.example.

SPEC.md описывает JWT и TOTP, но не колонки учётных данных и не имена
AUTH_PASSWORD, TOTP_SECRET, OLLAMA_MODEL и MCP_SSE_URLS. Эти четыре
переменные не попадают в PostgreSQL: в ERD у USERS нет атрибутов входа.
"""

from __future__ import annotations

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = ""
    redis_url: str = "redis://redis:6379/0"
    qdrant_url: str = "http://qdrant:6333"
    ollama_base_url: str = "http://ollama:11434"
    jwt_secret: str = ""
    ollama_model: str = ""
    mcp_sse_urls: str = ""
    auth_password: str = ""
    totp_secret: str = ""

    @field_validator(
        "database_url",
        "redis_url",
        "qdrant_url",
        "ollama_base_url",
        "jwt_secret",
        "ollama_model",
        "mcp_sse_urls",
        "totp_secret",
        mode="before",
    )
    @classmethod
    def _strip(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value


def load_settings() -> Settings:
    return Settings()
