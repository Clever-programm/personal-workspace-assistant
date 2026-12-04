"""mcp-github: чтение Issue, Pull Request, проверок и коммитов по Personal Access Token.

Образ копирует только ``server.py`` и ``schemas.py``, поэтому модуль не импортирует ``core/``.
Перед запросом к GitHub читается ключ ``GAME_MODE``. При значении ``1`` запрос не уходит
и PostgreSQL не открывается. Таблицы из ERD этот сервер не пишет: спецификация не задаёт
соответствие полей GitHub колонкам ``TASKS``.
"""

from __future__ import annotations

import os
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
    CheckStatus,
    CheckStatusList,
    CommitSummary,
    CommitSummaryList,
    GameModeReading,
    IssueList,
    OpenPullRequest,
    PullRequestList,
)

GAME_MODE_KEY = "GAME_MODE"
_ASYNCPG_PREFIX = "postgresql+asyncpg://"
_DEFAULT_REDIS_URL = "redis://redis:6379/0"
_ISSUE_PAGE = "100"
_PR_LIMIT = 20
_REPO_PAGE = "20"
_COMMIT_PAGE = "20"
_CHECK_PAGE = "100"
_IN_PROGRESS = frozenset({"queued", "in_progress", "pending", "waiting", "requested"})
_FAILURE = frozenset({"failure", "cancelled", "timed_out", "action_required", "startup_failure"})
_USER_AGENT = "personal-os-mcp-github"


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


def github_base_url(raw: str) -> str:
    """Адрес со схемой остаётся как есть. Без схемы конфигурация не принимается."""

    text = raw.strip().rstrip("/")
    if text.startswith("https://") or text.startswith("http://"):
        return text
    msg = "GITHUB_API_URL must be an http(s) URL"
    raise RuntimeError(msg)


def require_github_config() -> tuple[str, str]:
    """Только ``GITHUB_API_URL`` и ``GITHUB_API_TOKEN``. Другие имена не читаются."""

    raw_url = os.environ.get("GITHUB_API_URL", "").strip()
    token = os.environ.get("GITHUB_API_TOKEN", "").strip()
    if not raw_url:
        msg = "GITHUB_API_URL is not set"
        raise RuntimeError(msg)
    if not token:
        msg = "GITHUB_API_TOKEN is not set"
        raise RuntimeError(msg)
    return github_base_url(raw_url), token


def github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": _USER_AGENT,
    }


def api_url(base: str, path: str) -> str:
    return f"{base}/{path.lstrip('/')}"


def repository_from_url(url: str) -> str:
    marker = "/repos/"
    index = url.find(marker)
    if index < 0:
        msg = "GitHub: repository_url без /repos/"
        raise RuntimeError(msg)
    name = url[index + len(marker) :].strip("/")
    owner, sep, repo = name.partition("/")
    if not sep or not owner or not repo or "/" in repo:
        msg = "GitHub: repository_url не owner/name"
        raise RuntimeError(msg)
    return f"{owner}/{repo}"


def split_repository(repository: str) -> tuple[str, str]:
    text = repository.strip().strip("/")
    owner, sep, name = text.partition("/")
    if not sep or not owner or not name or "/" in name:
        msg = "GitHub: репозиторий задаётся как owner/name"
        raise RuntimeError(msg)
    return owner, name


async def github_json(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, str],
    what: str,
    *,
    skip_status: frozenset[int] = frozenset(),
) -> object | None:
    response = await client.get(url, params=params)
    if response.status_code in skip_status:
        return None
    if response.status_code >= 400:
        msg = f"GitHub {what}: HTTP {response.status_code}"
        raise RuntimeError(msg)
    try:
        payload: object = response.json()
    except ValueError as exc:
        msg = f"GitHub {what}: не JSON"
        raise RuntimeError(msg) from exc
    return payload


def as_mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        msg = "GitHub: ожидался объект"
        raise RuntimeError(msg)
    mapped: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            msg = "GitHub: ключ не строка"
            raise RuntimeError(msg)
        mapped[key] = item
    return mapped


def required_payload(payload: object | None, what: str) -> object:
    if payload is None:
        msg = f"GitHub {what}: пустой ответ"
        raise RuntimeError(msg)
    return payload


def object_rows(payload: object, what: str) -> list[dict[str, object]]:
    if not isinstance(payload, list):
        msg = f"GitHub {what}: ожидался список"
        raise RuntimeError(msg)
    return [as_mapping(item) for item in payload]


def req_int(row: dict[str, object], key: str) -> int:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"GitHub: поле {key} не целое"
        raise RuntimeError(msg)
    return value


def req_str(row: dict[str, object], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str):
        msg = f"GitHub: поле {key} не строка"
        raise RuntimeError(msg)
    return value


def opt_str(row: dict[str, object], key: str) -> str | None:
    value = row.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        msg = f"GitHub: поле {key} не строка"
        raise RuntimeError(msg)
    return value


def opt_int(row: dict[str, object], key: str) -> int | None:
    value = row.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"GitHub: поле {key} не целое"
        raise RuntimeError(msg)
    return value


def parse_issue(row: dict[str, object]) -> AssignedIssue:
    return AssignedIssue(
        id=req_int(row, "id"),
        number=req_int(row, "number"),
        repository=repository_from_url(req_str(row, "repository_url")),
        title=req_str(row, "title"),
        state=req_str(row, "state"),
        html_url=req_str(row, "html_url"),
    )


def parse_pull(row: dict[str, object]) -> OpenPullRequest:
    head = as_mapping(row.get("head"))
    base = as_mapping(row.get("base"))
    repo = as_mapping(base.get("repo"))
    return OpenPullRequest(
        id=req_int(row, "id"),
        number=req_int(row, "number"),
        repository=req_str(repo, "full_name"),
        title=req_str(row, "title"),
        state=req_str(row, "state"),
        mergeable_state=opt_str(row, "mergeable_state"),
        source_branch=req_str(head, "ref"),
        target_branch=req_str(base, "ref"),
        html_url=req_str(row, "html_url"),
    )


def rollup_checks(runs: list[dict[str, object]]) -> tuple[str | None, str | None]:
    """Общий статус проверок одного коммита. Незавершённая проверка важнее итога."""

    if not runs:
        return None, None
    if any(opt_str(run, "status") in _IN_PROGRESS for run in runs):
        return "in_progress", None
    conclusions = [opt_str(run, "conclusion") or "" for run in runs]
    if any(item in _FAILURE for item in conclusions):
        return "completed", "failure"
    if any(item == "success" for item in conclusions):
        return "completed", "success"
    if any(item == "neutral" for item in conclusions):
        return "completed", "neutral"
    if any(item == "skipped" for item in conclusions):
        return "completed", "skipped"
    return "completed", None


def parse_commit(row: dict[str, object]) -> CommitSummary | None:
    if opt_str(row, "type") != "PushEvent":
        return None
    payload = as_mapping(row.get("payload"))
    repo = as_mapping(row.get("repo"))
    commits = payload.get("commits")
    title: str | None = None
    if isinstance(commits, list) and commits:
        message = opt_str(as_mapping(commits[-1]), "message")
        if message is not None:
            first = message.splitlines()[0].strip()
            title = first or None
    ref = opt_str(payload, "ref")
    if ref is not None and ref.startswith("refs/heads/"):
        ref = ref.removeprefix("refs/heads/")
    return CommitSummary(
        repository=opt_str(repo, "name"),
        ref=ref,
        title=title,
        commit_count=opt_int(payload, "size"),
        sha=opt_str(payload, "head"),
        created_at=opt_str(row, "created_at"),
    )


async def fetch_assigned_issues(client: httpx.AsyncClient, base: str) -> list[AssignedIssue]:
    payload = await github_json(
        client,
        api_url(base, "issues"),
        {"filter": "assigned", "state": "open", "per_page": _ISSUE_PAGE},
        "issues",
    )
    issues: list[AssignedIssue] = []
    for row in object_rows(required_payload(payload, "issues"), "issues"):
        if row.get("pull_request") is not None:
            continue
        issues.append(parse_issue(row))
    return issues


async def fetch_open_pull_requests(
    client: httpx.AsyncClient,
    base: str,
) -> list[OpenPullRequest]:
    """Открытые PR автора или исполнителя. Берётся из списка Issues, не из Search."""

    urls: list[str] = []
    seen: set[int] = set()
    for filt in ("created", "assigned"):
        payload = await github_json(
            client,
            api_url(base, "issues"),
            {"filter": filt, "state": "open", "per_page": _ISSUE_PAGE},
            "pulls",
        )
        rows = object_rows(required_payload(payload, "pulls"), "pulls")
        for row in rows:
            if row.get("pull_request") is None:
                continue
            identity = req_int(row, "id")
            if identity in seen:
                continue
            seen.add(identity)
            link = as_mapping(row.get("pull_request"))
            urls.append(req_str(link, "url"))
            if len(urls) >= _PR_LIMIT:
                break
        if len(urls) >= _PR_LIMIT:
            break
    pulls: list[OpenPullRequest] = []
    for url in urls:
        detail = await github_json(client, url, {}, "pull")
        pulls.append(parse_pull(as_mapping(required_payload(detail, "pull"))))
    return pulls


async def fetch_pushed_repositories(
    client: httpx.AsyncClient,
    base: str,
) -> list[tuple[str, str]]:
    payload = await github_json(
        client,
        api_url(base, "user/repos"),
        {
            "sort": "pushed",
            "per_page": _REPO_PAGE,
            "affiliation": "owner,collaborator,organization_member",
        },
        "repos",
    )
    repos: list[tuple[str, str]] = []
    for row in object_rows(required_payload(payload, "repos"), "repos"):
        repos.append((req_str(row, "full_name"), req_str(row, "default_branch")))
    return repos


async def fetch_repository(
    client: httpx.AsyncClient,
    base: str,
    repository: str,
) -> tuple[str, str]:
    owner, name = split_repository(repository)
    path = f"repos/{quote(owner, safe='')}/{quote(name, safe='')}"
    payload = await github_json(client, api_url(base, path), {}, "repo")
    row = as_mapping(required_payload(payload, "repo"))
    return req_str(row, "full_name"), req_str(row, "default_branch")


async def fetch_check_status(
    client: httpx.AsyncClient,
    base: str,
    repository: str,
    branch: str,
) -> CheckStatus:
    owner, name = split_repository(repository)
    owner_q = quote(owner, safe="")
    name_q = quote(name, safe="")
    commit_path = f"repos/{owner_q}/{name_q}/commits/{quote(branch, safe='')}"
    commit = await github_json(
        client,
        api_url(base, commit_path),
        {},
        "commit",
        skip_status=frozenset({409}),
    )
    if commit is None:
        return CheckStatus(
            repository=repository,
            sha=None,
            status=None,
            conclusion=None,
            check_count=0,
            html_url=None,
        )
    commit_row = as_mapping(commit)
    sha = req_str(commit_row, "sha")
    checks_path = f"repos/{owner_q}/{name_q}/commits/{quote(sha, safe='')}/check-runs"
    payload = await github_json(
        client,
        api_url(base, checks_path),
        {"per_page": _CHECK_PAGE},
        "checks",
    )
    body = as_mapping(required_payload(payload, "checks"))
    runs = object_rows(body.get("check_runs"), "checks")
    status, conclusion = rollup_checks(runs)
    return CheckStatus(
        repository=repository,
        sha=sha,
        status=status,
        conclusion=conclusion,
        check_count=req_int(body, "total_count"),
        html_url=opt_str(commit_row, "html_url"),
    )


async def fetch_check_statuses(
    client: httpx.AsyncClient,
    base: str,
    repository: str | None,
) -> list[CheckStatus]:
    if repository:
        full_name, branch = await fetch_repository(client, base, repository)
        return [await fetch_check_status(client, base, full_name, branch)]
    statuses: list[CheckStatus] = []
    for full_name, branch in await fetch_pushed_repositories(client, base):
        statuses.append(await fetch_check_status(client, base, full_name, branch))
    return statuses


def parse_repo_commit(row: dict[str, object], repository: str, ref: str) -> CommitSummary:
    commit = as_mapping(row.get("commit"))
    message = opt_str(commit, "message")
    title: str | None = None
    if message is not None:
        first = message.splitlines()[0].strip()
        title = first or None
    person: dict[str, object] = {}
    if commit.get("author") is not None:
        person = as_mapping(commit.get("author"))
    return CommitSummary(
        repository=repository,
        ref=ref,
        title=title,
        commit_count=1,
        sha=req_str(row, "sha"),
        created_at=opt_str(person, "date"),
    )


async def fetch_recent_commits_from_repos(
    client: httpx.AsyncClient,
    base: str,
) -> list[CommitSummary]:
    """Если ``/user/events`` закрыт: последний коммит автора на ветке по умолчанию."""

    user = as_mapping(
        required_payload(await github_json(client, api_url(base, "user"), {}, "user"), "user")
    )
    login = req_str(user, "login")
    commits: list[CommitSummary] = []
    for repository, branch in await fetch_pushed_repositories(client, base):
        owner, name = split_repository(repository)
        path = f"repos/{quote(owner, safe='')}/{quote(name, safe='')}/commits"
        payload = await github_json(
            client,
            api_url(base, path),
            {"author": login, "sha": branch, "per_page": "1"},
            "commits",
            skip_status=frozenset({404, 409}),
        )
        if payload is None:
            continue
        rows = object_rows(payload, "commits")
        if not rows:
            continue
        commits.append(parse_repo_commit(rows[0], repository, branch))
    return commits


async def fetch_recent_commits(client: httpx.AsyncClient, base: str) -> list[CommitSummary]:
    payload = await github_json(
        client,
        api_url(base, "user/events"),
        {"per_page": _COMMIT_PAGE},
        "events",
        skip_status=frozenset({403, 404}),
    )
    if payload is None:
        return await fetch_recent_commits_from_repos(client, base)
    commits: list[CommitSummary] = []
    for row in object_rows(required_payload(payload, "events"), "events"):
        summary = parse_commit(row)
        if summary is not None:
            commits.append(summary)
    return commits


def _client(token: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers=github_headers(token),
        timeout=30.0,
        follow_redirects=False,
    )


async def collect_issues(redis: RedisReader) -> IssueList:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return IssueList(game_mode=reading.value, deferred=True, issues=None)
    base, token = require_github_config()
    async with _client(token) as client:
        issues = await fetch_assigned_issues(client, base)
    return IssueList(game_mode=reading.value, deferred=False, issues=issues)


async def collect_open_pull_requests(redis: RedisReader) -> PullRequestList:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return PullRequestList(game_mode=reading.value, deferred=True, pull_requests=None)
    base, token = require_github_config()
    async with _client(token) as client:
        pull_requests = await fetch_open_pull_requests(client, base)
    return PullRequestList(
        game_mode=reading.value,
        deferred=False,
        pull_requests=pull_requests,
    )


async def collect_check_status(
    redis: RedisReader,
    repository: str | None = None,
) -> CheckStatusList:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return CheckStatusList(game_mode=reading.value, deferred=True, checks=None)
    base, token = require_github_config()
    cleaned = repository.strip() if repository else ""
    async with _client(token) as client:
        checks = await fetch_check_statuses(client, base, cleaned or None)
    return CheckStatusList(game_mode=reading.value, deferred=False, checks=checks)


async def collect_recent_commits(redis: RedisReader) -> CommitSummaryList:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return CommitSummaryList(game_mode=reading.value, deferred=True, commits=None)
    base, token = require_github_config()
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


mcp: FastMCP[Any] = FastMCP("mcp-github", lifespan=lifespan)


def _runtime(ctx: Context) -> Runtime:
    found: object = ctx.lifespan_context.get("runtime")
    if isinstance(found, Runtime):
        return found
    msg = "PostgreSQL и Redis не подключены"
    raise RuntimeError(msg)


@mcp.tool
async def get_my_issues(ctx: Context) -> IssueList:
    """Открытые Issue, назначенные владельцу токена. При GAME_MODE=1 GitHub не вызывается."""

    return await collect_issues(_runtime(ctx).redis)


@mcp.tool
async def get_open_pull_requests(ctx: Context) -> PullRequestList:
    """Открытые Pull Request, где владелец токена автор или исполнитель. Не больше 20."""

    return await collect_open_pull_requests(_runtime(ctx).redis)


@mcp.tool
async def get_check_status(ctx: Context, repository: str | None = None) -> CheckStatusList:
    """Check Runs на последнем коммите ветки по умолчанию. Без repository — до 20 репозиториев."""

    return await collect_check_status(_runtime(ctx).redis, repository)


@mcp.tool
async def get_recent_commits_summary(ctx: Context) -> CommitSummaryList:
    """Сводка недавних push-событий владельца токена."""

    return await collect_recent_commits(_runtime(ctx).redis)


if __name__ == "__main__":
    # Шаблон остаётся на stdio. Этот сервис в compose должен отвечать по SSE.
    mcp.run(transport="sse", host="0.0.0.0", port=8000)
