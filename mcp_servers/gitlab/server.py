"""mcp-gitlab: чтение Issue, Merge Request, пайплайнов и коммитов по Personal Access Token.

Образ копирует только ``server.py`` и ``schemas.py``, поэтому модуль не импортирует ``core/``.
Перед запросом к GitLab читается ключ ``GAME_MODE``. При значении ``1`` запрос не уходит
и PostgreSQL не открывается. Таблицы из ERD этот сервер не пишет: спецификация не задаёт
соответствие полей GitLab колонкам ``TASKS``.
"""

from __future__ import annotations

import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol
from urllib.parse import quote

import httpx
from fastmcp import FastMCP
from fastmcp.server.context import Context
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from schemas import (
    AssignedIssue,
    CommitSummary,
    CommitSummaryList,
    GameModeReading,
    IssueList,
    MergeRequestList,
    OpenMergeRequest,
    PipelineStatus,
    PipelineStatusList,
)

GAME_MODE_KEY = "GAME_MODE"
_ASYNCPG_PREFIX = "postgresql+asyncpg://"
_DEFAULT_REDIS_URL = "redis://redis:6379/0"
_ISSUE_PAGE = "100"
_MR_PAGE = "100"
_PROJECT_PAGE = "20"
_COMMIT_PAGE = "20"
_HOST_PORT = re.compile(r"^[A-Za-z0-9.-]+:\d{1,5}$")


class RedisReader(Protocol):
    """Минимум клиента Redis с ``decode_responses``: чтение одного ключа."""

    async def get(self, name: str) -> str | None: ...


class Runtime:
    """Клиенты, которые lifespan отдаёт инструменту."""

    def __init__(
        self,
        redis: RedisReader,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.redis = redis
        self.session_factory = session_factory


def game_mode_active(value: str | None) -> bool:
    """Активен только при значении ``1``. ``0`` и отсутствие ключа — обычный режим."""

    return value == "1"


def read_game_mode(value: str | None) -> GameModeReading:
    return GameModeReading(value=value, active=game_mode_active(value))


def require_database_url(database_url: str) -> str:
    url = database_url.strip()
    if not url:
        msg = "DATABASE_URL is not set"
        raise RuntimeError(msg)
    if not url.startswith(_ASYNCPG_PREFIX):
        msg = "DATABASE_URL must use the postgresql+asyncpg driver"
        raise RuntimeError(msg)
    return url


def redis_url_from_env() -> str:
    raw = os.environ.get("REDIS_URL", _DEFAULT_REDIS_URL).strip()
    return raw or _DEFAULT_REDIS_URL


def open_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(require_database_url(database_url), pool_pre_ping=True)


def open_redis(url: str) -> Redis:
    return Redis.from_url(url, decode_responses=True)


class AsyncRedisReader:
    """Чтение ключей. ``decode_responses`` включён, наружу уходит только строка."""

    def __init__(self, client: Redis) -> None:
        self._client = client

    async def get(self, name: str) -> str | None:
        value: object = await self._client.get(name)
        if isinstance(value, str) or value is None:
            return value
        return None

    async def aclose(self) -> None:
        await self._client.aclose()


def gitlab_base_url(raw: str) -> str:
    """Адрес со схемой остаётся как есть. ``host:port`` запрашивается по ``http``."""

    text = raw.strip().rstrip("/")
    if text.startswith("https://") or text.startswith("http://"):
        return text
    if _HOST_PORT.fullmatch(text):
        return f"http://{text}"
    msg = "GitLab address must be host:port or an http(s) URL"
    raise RuntimeError(msg)


def require_gitlab_config() -> tuple[str, str]:
    """Корпоративные имена важнее. ``GITLAB_URL`` и ``GITLAB_TOKEN`` остаются запасными."""

    corp_addr = os.environ.get("GITLAB_FULLADDR_CORP_1", "").strip()
    corp_token = os.environ.get("GITLAB_API_TOKEN_CORP_1", "").strip()
    old_url = os.environ.get("GITLAB_URL", "").strip()
    old_token = os.environ.get("GITLAB_TOKEN", "").strip()
    if corp_addr:
        raw_url = corp_addr
        token = corp_token or old_token
    else:
        raw_url = old_url
        token = old_token or corp_token
    if not raw_url:
        msg = "GITLAB_URL is not set"
        raise RuntimeError(msg)
    if not token:
        msg = "GITLAB_TOKEN is not set"
        raise RuntimeError(msg)
    return gitlab_base_url(raw_url), token


def gitlab_headers(token: str) -> dict[str, str]:
    return {"PRIVATE-TOKEN": token}


def api_url(base: str, path: str) -> str:
    return f"{base}/api/v4/{path.lstrip('/')}"


def project_api_id(project: str) -> str:
    text = project.strip().strip("/")
    if text.isdigit():
        return text
    return quote(text, safe="")


async def gitlab_json(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, str],
    what: str,
) -> object:
    response = await client.get(url, params=params)
    if response.status_code >= 400:
        msg = f"GitLab {what}: HTTP {response.status_code}"
        raise RuntimeError(msg)
    try:
        payload: object = response.json()
    except ValueError as exc:
        msg = f"GitLab {what}: не JSON"
        raise RuntimeError(msg) from exc
    return payload


def as_mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        msg = "GitLab: ожидался объект"
        raise RuntimeError(msg)
    mapped: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            msg = "GitLab: ключ не строка"
            raise RuntimeError(msg)
        mapped[key] = item
    return mapped


def object_rows(payload: object, what: str) -> list[dict[str, object]]:
    if not isinstance(payload, list):
        msg = f"GitLab {what}: ожидался список"
        raise RuntimeError(msg)
    return [as_mapping(item) for item in payload]


def req_int(row: dict[str, object], key: str) -> int:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"GitLab: поле {key} не целое"
        raise RuntimeError(msg)
    return value


def req_str(row: dict[str, object], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str):
        msg = f"GitLab: поле {key} не строка"
        raise RuntimeError(msg)
    return value


def opt_str(row: dict[str, object], key: str) -> str | None:
    value = row.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        msg = f"GitLab: поле {key} не строка"
        raise RuntimeError(msg)
    return value


def opt_int(row: dict[str, object], key: str) -> int | None:
    value = row.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"GitLab: поле {key} не целое"
        raise RuntimeError(msg)
    return value


def parse_issue(row: dict[str, object]) -> AssignedIssue:
    return AssignedIssue(
        id=req_int(row, "id"),
        iid=req_int(row, "iid"),
        project_id=req_int(row, "project_id"),
        title=req_str(row, "title"),
        state=req_str(row, "state"),
        web_url=req_str(row, "web_url"),
    )


def parse_merge_request(row: dict[str, object]) -> OpenMergeRequest:
    return OpenMergeRequest(
        id=req_int(row, "id"),
        iid=req_int(row, "iid"),
        project_id=req_int(row, "project_id"),
        title=req_str(row, "title"),
        state=req_str(row, "state"),
        merge_status=opt_str(row, "merge_status"),
        source_branch=req_str(row, "source_branch"),
        target_branch=req_str(row, "target_branch"),
        web_url=req_str(row, "web_url"),
    )


def parse_project(row: dict[str, object]) -> tuple[int, str]:
    return req_int(row, "id"), req_str(row, "path_with_namespace")


def parse_pipeline(row: dict[str, object], project_id: int, project_path: str) -> PipelineStatus:
    return PipelineStatus(
        project_id=project_id,
        project_path=project_path,
        pipeline_id=req_int(row, "id"),
        status=req_str(row, "status"),
        ref=opt_str(row, "ref"),
        web_url=opt_str(row, "web_url"),
    )


def parse_commit(row: dict[str, object]) -> CommitSummary | None:
    action = opt_str(row, "action_name") or ""
    if "push" not in action.casefold():
        return None
    push = row.get("push_data")
    if push is None:
        return None
    data = as_mapping(push)
    return CommitSummary(
        project_id=opt_int(row, "project_id"),
        ref=opt_str(data, "ref"),
        title=opt_str(data, "commit_title"),
        commit_count=opt_int(data, "commit_count"),
        sha=opt_str(data, "commit_to"),
        created_at=opt_str(row, "created_at"),
    )


async def fetch_assigned_issues(client: httpx.AsyncClient, base: str) -> list[AssignedIssue]:
    payload = await gitlab_json(
        client,
        api_url(base, "issues"),
        {"scope": "assigned_to_me", "state": "opened", "per_page": _ISSUE_PAGE},
        "issues",
    )
    return [parse_issue(row) for row in object_rows(payload, "issues")]


async def fetch_open_merge_requests(
    client: httpx.AsyncClient,
    base: str,
) -> list[OpenMergeRequest]:
    payload = await gitlab_json(
        client,
        api_url(base, "merge_requests"),
        {"scope": "assigned_to_me", "state": "opened", "per_page": _MR_PAGE},
        "merge_requests",
    )
    return [parse_merge_request(row) for row in object_rows(payload, "merge_requests")]


async def fetch_member_projects(client: httpx.AsyncClient, base: str) -> list[tuple[int, str]]:
    payload = await gitlab_json(
        client,
        api_url(base, "projects"),
        {
            "membership": "true",
            "simple": "true",
            "per_page": _PROJECT_PAGE,
            "order_by": "last_activity_at",
            "sort": "desc",
        },
        "projects",
    )
    return [parse_project(row) for row in object_rows(payload, "projects")]


async def fetch_project(client: httpx.AsyncClient, base: str, project: str) -> tuple[int, str]:
    payload = await gitlab_json(
        client,
        api_url(base, f"projects/{project_api_id(project)}"),
        {},
        "project",
    )
    return parse_project(as_mapping(payload))


async def fetch_latest_pipeline(
    client: httpx.AsyncClient,
    base: str,
    project_id: int,
    project_path: str,
) -> PipelineStatus:
    payload = await gitlab_json(
        client,
        api_url(base, f"projects/{project_id}/pipelines"),
        {"per_page": "1"},
        "pipelines",
    )
    rows = object_rows(payload, "pipelines")
    if not rows:
        return PipelineStatus(
            project_id=project_id,
            project_path=project_path,
            pipeline_id=None,
            status=None,
            ref=None,
            web_url=None,
        )
    return parse_pipeline(rows[0], project_id, project_path)


async def fetch_pipeline_statuses(
    client: httpx.AsyncClient,
    base: str,
    project: str | None,
) -> list[PipelineStatus]:
    if project:
        project_id, path = await fetch_project(client, base, project)
        return [await fetch_latest_pipeline(client, base, project_id, path)]
    projects = await fetch_member_projects(client, base)
    statuses: list[PipelineStatus] = []
    for project_id, path in projects:
        statuses.append(await fetch_latest_pipeline(client, base, project_id, path))
    return statuses


async def fetch_recent_commits(client: httpx.AsyncClient, base: str) -> list[CommitSummary]:
    payload = await gitlab_json(
        client,
        api_url(base, "events"),
        {"action": "pushed", "per_page": _COMMIT_PAGE},
        "events",
    )
    commits: list[CommitSummary] = []
    for row in object_rows(payload, "events"):
        summary = parse_commit(row)
        if summary is not None:
            commits.append(summary)
    return commits


def _client(token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers=gitlab_headers(token),
        timeout=30.0,
        follow_redirects=False,
    )


async def collect_issues(redis: RedisReader) -> IssueList:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return IssueList(game_mode=reading.value, deferred=True, issues=None)
    base, token = require_gitlab_config()
    async with _client(token) as client:
        issues = await fetch_assigned_issues(client, base)
    return IssueList(game_mode=reading.value, deferred=False, issues=issues)


async def collect_open_merge_requests(redis: RedisReader) -> MergeRequestList:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return MergeRequestList(game_mode=reading.value, deferred=True, merge_requests=None)
    base, token = require_gitlab_config()
    async with _client(token) as client:
        merge_requests = await fetch_open_merge_requests(client, base)
    return MergeRequestList(game_mode=reading.value, deferred=False, merge_requests=merge_requests)


async def collect_pipeline_status(
    redis: RedisReader,
    project: str | None = None,
) -> PipelineStatusList:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return PipelineStatusList(game_mode=reading.value, deferred=True, pipelines=None)
    base, token = require_gitlab_config()
    cleaned = project.strip() if project else ""
    async with _client(token) as client:
        pipelines = await fetch_pipeline_statuses(client, base, cleaned or None)
    return PipelineStatusList(game_mode=reading.value, deferred=False, pipelines=pipelines)


async def collect_recent_commits(redis: RedisReader) -> CommitSummaryList:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return CommitSummaryList(game_mode=reading.value, deferred=True, commits=None)
    base, token = require_gitlab_config()
    async with _client(token) as client:
        commits = await fetch_recent_commits(client, base)
    return CommitSummaryList(game_mode=reading.value, deferred=False, commits=commits)


@asynccontextmanager
async def lifespan(_server: FastMCP[Any]) -> AsyncIterator[dict[str, Any]]:
    database_url = os.environ.get("DATABASE_URL", "")
    engine = open_engine(database_url)
    redis = AsyncRedisReader(open_redis(redis_url_from_env()))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield {"runtime": Runtime(redis, factory)}
    finally:
        await redis.aclose()
        await engine.dispose()


mcp: FastMCP[Any] = FastMCP("mcp-gitlab", lifespan=lifespan)


def _runtime(ctx: Context) -> Runtime:
    found: object = ctx.lifespan_context.get("runtime")
    if isinstance(found, Runtime):
        return found
    msg = "PostgreSQL и Redis не подключены"
    raise RuntimeError(msg)


@mcp.tool
async def get_my_issues(ctx: Context) -> IssueList:
    """Открытые Issue, назначенные владельцу токена. При GAME_MODE=1 GitLab не вызывается."""

    return await collect_issues(_runtime(ctx).redis)


@mcp.tool
async def get_open_merge_requests(ctx: Context) -> MergeRequestList:
    """Открытые Merge Request, назначенные владельцу токена, и их merge_status."""

    return await collect_open_merge_requests(_runtime(ctx).redis)


@mcp.tool
async def get_pipeline_status(ctx: Context, project: str | None = None) -> PipelineStatusList:
    """Последний пайплайн проекта. Без project — до 20 проектов, где пользователь участник."""

    return await collect_pipeline_status(_runtime(ctx).redis, project)


@mcp.tool
async def get_recent_commits_summary(ctx: Context) -> CommitSummaryList:
    """Сводка недавних push-событий владельца токена."""

    return await collect_recent_commits(_runtime(ctx).redis)


if __name__ == "__main__":
    # Шаблон остаётся на stdio. Этот сервис в compose должен отвечать по SSE.
    mcp.run(transport="sse", host="0.0.0.0", port=8000)
