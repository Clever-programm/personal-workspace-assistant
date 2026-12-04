from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from schemas import (
    AssignedIssue,
    CheckStatus,
    CheckStatusList,
    CommitSummary,
    CommitSummaryList,
    IssueList,
    OpenPullRequest,
    PullRequestList,
)
from server import (
    GAME_MODE_KEY,
    Runtime,
    collect_check_status,
    collect_issues,
    collect_open_pull_requests,
    collect_recent_commits,
    game_mode_active,
    github_base_url,
    lifespan,
    mcp,
    require_database_url,
    require_github_config,
    rollup_checks,
    split_repository,
)

_BASE = "https://api.github.com"
_TOKEN = "super-secret-token"
_REPO = f"{_BASE}/repos/octo/hello"


class FakeRedis:
    def __init__(self, value: str | None) -> None:
        self.value = value
        self.gets: list[str] = []

    async def get(self, name: str) -> str | None:
        self.gets.append(name)
        return self.value


def _clear_github(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    monkeypatch.delenv("GITHUB_API_TOKEN", raising=False)


def _use_github(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_github(monkeypatch)
    monkeypatch.setenv("GITHUB_API_URL", _BASE)
    monkeypatch.setenv("GITHUB_API_TOKEN", _TOKEN)


def _issue_payload() -> dict[str, object]:
    return {
        "id": 11,
        "number": 7,
        "title": "Починить сборку",
        "state": "open",
        "html_url": "https://github.com/octo/hello/issues/7",
        "repository_url": _REPO,
        "node_id": "лишнее",
    }


def _pull_list_item(identity: int, number: int) -> dict[str, object]:
    return {
        "id": identity,
        "number": number,
        "title": "Черновик",
        "pull_request": {"url": f"{_REPO}/pulls/{number}"},
    }


def _pull_payload(identity: int, number: int, branch: str) -> dict[str, object]:
    return {
        "id": identity,
        "number": number,
        "title": "Черновик",
        "state": "open",
        "mergeable_state": "clean",
        "html_url": f"https://github.com/octo/hello/pull/{number}",
        "head": {"ref": branch, "sha": "aaa"},
        "base": {"ref": "main", "repo": {"full_name": "octo/hello"}},
    }


def test_game_mode_is_active_only_for_one() -> None:
    assert game_mode_active("1") is True
    assert game_mode_active("0") is False
    assert game_mode_active(None) is False
    assert game_mode_active("true") is False


def test_database_url_requires_asyncpg() -> None:
    url = "postgresql+asyncpg://personal_os:secret@postgres:5432/personal_os"
    assert require_database_url(f"  {url}  ") == url
    with pytest.raises(RuntimeError, match="is not set"):
        require_database_url("  ")
    with pytest.raises(RuntimeError, match="postgresql\\+asyncpg"):
        require_database_url("postgresql://personal_os:secret@postgres:5432/personal_os")


def test_repository_is_owner_and_name() -> None:
    assert split_repository(" octo/hello ") == ("octo", "hello")
    with pytest.raises(RuntimeError, match="owner/name"):
        split_repository("hello")


def test_rollup_prefers_an_unfinished_run_and_then_failure() -> None:
    assert rollup_checks([]) == (None, None)
    running: list[dict[str, object]] = [{"status": "in_progress", "conclusion": None}]
    assert rollup_checks(running) == ("in_progress", None)
    mixed: list[dict[str, object]] = [
        {"status": "completed", "conclusion": "success"},
        {"status": "completed", "conclusion": "failure"},
    ]
    assert rollup_checks(mixed) == ("completed", "failure")
    success: list[dict[str, object]] = [{"status": "completed", "conclusion": "success"}]
    assert rollup_checks(success) == (
        "completed",
        "success",
    )


def test_server_does_not_import_core() -> None:
    source = Path(__file__).resolve().parents[1].joinpath("server.py").read_text(encoding="utf-8")
    assert "import core" not in source
    assert "from core" not in source
    assert "INSERT" not in source
    assert "GITLAB_" not in source


def test_models_reject_unknown_fields() -> None:
    with pytest.raises(ValueError):
        IssueList.model_validate({"game_mode": "0", "deferred": False, "issues": [], "extra": 1})


@pytest.mark.asyncio
async def test_game_mode_skips_github_and_does_not_need_a_token() -> None:
    redis = FakeRedis("1")
    with respx.mock:
        route = respx.get(url__regex=r".*").mock(return_value=httpx.Response(500))
        issues = await collect_issues(redis)
        pull_requests = await collect_open_pull_requests(redis)
        checks = await collect_check_status(redis, "octo/hello")
        commits = await collect_recent_commits(redis)
        assert route.called is False
    assert issues == IssueList(game_mode="1", deferred=True, issues=None)
    assert pull_requests == PullRequestList(game_mode="1", deferred=True, pull_requests=None)
    assert checks == CheckStatusList(game_mode="1", deferred=True, checks=None)
    assert commits == CommitSummaryList(game_mode="1", deferred=True, commits=None)
    assert redis.gets == [GAME_MODE_KEY, GAME_MODE_KEY, GAME_MODE_KEY, GAME_MODE_KEY]


@pytest.mark.asyncio
async def test_missing_github_url_raises_without_a_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github(monkeypatch)
    redis = FakeRedis(None)
    with respx.mock:
        route = respx.get(url__regex=r".*").mock(return_value=httpx.Response(500))
        with pytest.raises(RuntimeError, match="GITHUB_API_URL is not set"):
            await collect_issues(redis)
        assert route.called is False


@pytest.mark.asyncio
async def test_assigned_issues_use_the_token_and_drop_pull_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_github(monkeypatch)
    pull = _issue_payload()
    pull["number"] = 4
    pull["pull_request"] = {"url": f"{_REPO}/pulls/4"}
    with respx.mock:
        route = respx.get(f"{_BASE}/issues").mock(
            return_value=httpx.Response(200, json=[_issue_payload(), pull])
        )
        result = await collect_issues(FakeRedis("0"))
    request = route.calls[0].request
    assert request.headers["Authorization"] == f"Bearer {_TOKEN}"
    assert request.headers["Accept"] == "application/vnd.github+json"
    assert request.headers["User-Agent"] == "personal-os-mcp-github"
    assert request.url.params["filter"] == "assigned"
    assert request.url.params["state"] == "open"
    assert result.deferred is False
    assert result.issues == [
        AssignedIssue(
            id=11,
            number=7,
            repository="octo/hello",
            title="Починить сборку",
            state="open",
            html_url="https://github.com/octo/hello/issues/7",
        )
    ]


@pytest.mark.asyncio
async def test_http_error_does_not_repeat_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_github(monkeypatch)
    with respx.mock:
        respx.get(f"{_BASE}/issues").mock(
            return_value=httpx.Response(401, json={"message": _TOKEN})
        )
        with pytest.raises(RuntimeError, match="HTTP 401") as caught:
            await collect_issues(FakeRedis(None))
    assert _TOKEN not in str(caught.value)


@pytest.mark.asyncio
async def test_open_pull_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_github(monkeypatch)

    def issues(request: httpx.Request) -> httpx.Response:
        filt = request.url.params["filter"]
        if filt == "created":
            return httpx.Response(200, json=[_issue_payload(), _pull_list_item(21, 4)])
        if filt == "assigned":
            return httpx.Response(200, json=[_pull_list_item(21, 4), _pull_list_item(22, 5)])
        return httpx.Response(404)

    with respx.mock:
        route = respx.get(f"{_BASE}/issues").mock(side_effect=issues)
        respx.get(f"{_REPO}/pulls/4").mock(
            return_value=httpx.Response(200, json=_pull_payload(21, 4, "fix"))
        )
        respx.get(f"{_REPO}/pulls/5").mock(
            return_value=httpx.Response(200, json=_pull_payload(22, 5, "docs"))
        )
        result = await collect_open_pull_requests(FakeRedis(None))
    filters = [call.request.url.params["filter"] for call in route.calls]
    assert filters == ["created", "assigned"]
    assert result.pull_requests == [
        OpenPullRequest(
            id=21,
            number=4,
            repository="octo/hello",
            title="Черновик",
            state="open",
            mergeable_state="clean",
            source_branch="fix",
            target_branch="main",
            html_url="https://github.com/octo/hello/pull/4",
        ),
        OpenPullRequest(
            id=22,
            number=5,
            repository="octo/hello",
            title="Черновик",
            state="open",
            mergeable_state="clean",
            source_branch="docs",
            target_branch="main",
            html_url="https://github.com/octo/hello/pull/5",
        ),
    ]


@pytest.mark.asyncio
async def test_check_status_for_one_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_github(monkeypatch)
    with respx.mock:
        respx.get(_REPO).mock(
            return_value=httpx.Response(
                200,
                json={"full_name": "octo/hello", "default_branch": "main"},
            )
        )
        respx.get(f"{_REPO}/commits/main").mock(
            return_value=httpx.Response(
                200,
                json={"sha": "abc", "html_url": "https://github.com/octo/hello/commit/abc"},
            )
        )
        respx.get(f"{_REPO}/commits/abc/check-runs").mock(
            return_value=httpx.Response(
                200,
                json={
                    "total_count": 1,
                    "check_runs": [{"status": "completed", "conclusion": "success"}],
                },
            )
        )
        result = await collect_check_status(FakeRedis("0"), " octo/hello ")
    assert result.checks == [
        CheckStatus(
            repository="octo/hello",
            sha="abc",
            status="completed",
            conclusion="success",
            check_count=1,
            html_url="https://github.com/octo/hello/commit/abc",
        )
    ]


@pytest.mark.asyncio
async def test_check_status_for_an_empty_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_github(monkeypatch)
    with respx.mock:
        respx.get(f"{_BASE}/user/repos").mock(
            return_value=httpx.Response(
                200,
                json=[{"full_name": "octo/hello", "default_branch": "main"}],
            )
        )
        respx.get(f"{_REPO}/commits/main").mock(return_value=httpx.Response(409))
        result = await collect_check_status(FakeRedis(None))
    assert result.checks == [
        CheckStatus(
            repository="octo/hello",
            sha=None,
            status=None,
            conclusion=None,
            check_count=0,
            html_url=None,
        )
    ]


@pytest.mark.asyncio
async def test_recent_commits_summary_keeps_push_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_github(monkeypatch)
    events = [
        {
            "type": "PushEvent",
            "created_at": "2026-12-04T10:00:00Z",
            "repo": {"name": "octo/hello"},
            "payload": {
                "ref": "refs/heads/main",
                "head": "abc",
                "size": 2,
                "commits": [
                    {"message": "first"},
                    {"message": "fix\n\nbody"},
                ],
            },
        },
        {"type": "WatchEvent", "repo": {"name": "octo/hello"}, "payload": {}},
    ]
    with respx.mock:
        route = respx.get(f"{_BASE}/user/events").mock(
            return_value=httpx.Response(200, json=events)
        )
        result = await collect_recent_commits(FakeRedis("0"))
    assert route.calls[0].request.url.params["per_page"] == "20"
    assert result.commits == [
        CommitSummary(
            repository="octo/hello",
            ref="main",
            title="fix",
            commit_count=2,
            sha="abc",
            created_at="2026-12-04T10:00:00Z",
        )
    ]


@pytest.mark.asyncio
async def test_recent_commits_fall_back_when_events_are_hidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_github(monkeypatch)
    with respx.mock:
        respx.get(f"{_BASE}/user/events").mock(return_value=httpx.Response(404))
        respx.get(f"{_BASE}/user").mock(return_value=httpx.Response(200, json={"login": "octo"}))
        respx.get(f"{_BASE}/user/repos").mock(
            return_value=httpx.Response(
                200,
                json=[{"full_name": "octo/hello", "default_branch": "main"}],
            )
        )
        route = respx.get(f"{_REPO}/commits").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "sha": "abc",
                        "commit": {
                            "message": "fix\n\nbody",
                            "author": {"date": "2026-12-04T10:00:00Z"},
                        },
                    }
                ],
            )
        )
        result = await collect_recent_commits(FakeRedis(None))
    assert route.calls[0].request.url.params["author"] == "octo"
    assert route.calls[0].request.url.params["sha"] == "main"
    assert result.commits == [
        CommitSummary(
            repository="octo/hello",
            ref="main",
            title="fix",
            commit_count=1,
            sha="abc",
            created_at="2026-12-04T10:00:00Z",
        )
    ]


@pytest.mark.asyncio
async def test_lifespan_builds_runtime_without_calling_github(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://personal_os:secret@postgres:5432/personal_os",
    )
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    with respx.mock:
        route = respx.get(url__regex=r".*").mock(return_value=httpx.Response(500))
        async with lifespan(mcp) as state:
            runtime = state["runtime"]
            assert isinstance(runtime, Runtime)
        assert route.called is False


@pytest.mark.asyncio
async def test_tools_are_the_named_ones() -> None:
    tools = await mcp.list_tools()
    assert [tool.name for tool in tools] == [
        "get_my_issues",
        "get_open_pull_requests",
        "get_check_status",
        "get_recent_commits_summary",
    ]


def test_require_github_config_strips_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_github(monkeypatch)
    monkeypatch.setenv("GITHUB_API_URL", f"  {_BASE}/  ")
    monkeypatch.setenv("GITHUB_API_TOKEN", f"  {_TOKEN}  ")
    assert require_github_config() == (_BASE, _TOKEN)
    assert github_base_url(_BASE) == _BASE
    with pytest.raises(RuntimeError, match="http\\(s\\)"):
        github_base_url("api.github.com")
