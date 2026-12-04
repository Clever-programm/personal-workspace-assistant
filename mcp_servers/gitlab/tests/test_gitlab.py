from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from schemas import (
    AssignedIssue,
    CommitSummary,
    CommitSummaryList,
    IssueList,
    MergeRequestList,
    OpenMergeRequest,
    PipelineStatus,
    PipelineStatusList,
)
from server import (
    GAME_MODE_KEY,
    Runtime,
    collect_issues,
    collect_open_merge_requests,
    collect_pipeline_status,
    collect_recent_commits,
    game_mode_active,
    gitlab_base_url,
    lifespan,
    mcp,
    project_api_id,
    require_database_url,
    require_gitlab_config,
)

_BASE = "https://gitlab.example.com"
_TOKEN = "super-secret-token"


class FakeRedis:
    def __init__(self, value: str | None) -> None:
        self.value = value
        self.gets: list[str] = []

    async def get(self, name: str) -> str | None:
        self.gets.append(name)
        return self.value


def _issue_payload() -> dict[str, object]:
    return {
        "id": 11,
        "iid": 7,
        "project_id": 3,
        "title": "Починить сборку",
        "state": "opened",
        "web_url": f"{_BASE}/g/app/-/issues/7",
        "confidential": False,
    }


def _mr_payload() -> dict[str, object]:
    return {
        "id": 21,
        "iid": 4,
        "project_id": 3,
        "title": "Черновик",
        "state": "opened",
        "merge_status": "can_be_merged",
        "source_branch": "fix",
        "target_branch": "main",
        "web_url": f"{_BASE}/g/app/-/merge_requests/4",
    }


def _clear_gitlab(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "GITLAB_URL",
        "GITLAB_TOKEN",
        "GITLAB_FULLADDR_CORP_1",
        "GITLAB_API_TOKEN_CORP_1",
    ):
        monkeypatch.delenv(name, raising=False)


def _use_gitlab(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_gitlab(monkeypatch)
    monkeypatch.setenv("GITLAB_URL", _BASE)
    monkeypatch.setenv("GITLAB_TOKEN", _TOKEN)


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


def test_project_path_is_encoded_once() -> None:
    assert project_api_id("group/app") == "group%2Fapp"
    assert project_api_id("15") == "15"


def test_server_does_not_import_core() -> None:
    source = Path(__file__).resolve().parents[1].joinpath("server.py").read_text(encoding="utf-8")
    assert "import core" not in source
    assert "from core" not in source
    assert "INSERT" not in source


def test_models_reject_unknown_fields() -> None:
    with pytest.raises(ValueError):
        IssueList.model_validate({"game_mode": "0", "deferred": False, "issues": [], "extra": 1})


@pytest.mark.asyncio
async def test_game_mode_skips_gitlab_and_does_not_need_a_token() -> None:
    redis = FakeRedis("1")
    with respx.mock:
        route = respx.get(url__regex=r".*").mock(return_value=httpx.Response(500))
        issues = await collect_issues(redis)
        merge_requests = await collect_open_merge_requests(redis)
        pipelines = await collect_pipeline_status(redis, "group/app")
        commits = await collect_recent_commits(redis)
        assert route.called is False
    assert issues == IssueList(game_mode="1", deferred=True, issues=None)
    assert merge_requests == MergeRequestList(
        game_mode="1",
        deferred=True,
        merge_requests=None,
    )
    assert pipelines == PipelineStatusList(game_mode="1", deferred=True, pipelines=None)
    assert commits == CommitSummaryList(game_mode="1", deferred=True, commits=None)
    assert redis.gets == [GAME_MODE_KEY, GAME_MODE_KEY, GAME_MODE_KEY, GAME_MODE_KEY]


@pytest.mark.asyncio
async def test_missing_gitlab_url_raises_without_a_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_gitlab(monkeypatch)
    redis = FakeRedis(None)
    with respx.mock:
        route = respx.get(url__regex=r".*").mock(return_value=httpx.Response(500))
        with pytest.raises(RuntimeError, match="GITLAB_URL is not set"):
            await collect_issues(redis)
        assert route.called is False


@pytest.mark.asyncio
async def test_assigned_issues_use_the_token_and_drop_extra_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_gitlab(monkeypatch)
    with respx.mock:
        route = respx.get(f"{_BASE}/api/v4/issues").mock(
            return_value=httpx.Response(200, json=[_issue_payload()])
        )
        result = await collect_issues(FakeRedis("0"))
    request = route.calls[0].request
    assert request.headers["PRIVATE-TOKEN"] == _TOKEN
    assert request.url.params["scope"] == "assigned_to_me"
    assert request.url.params["state"] == "opened"
    assert result.deferred is False
    assert result.issues == [
        AssignedIssue(
            id=11,
            iid=7,
            project_id=3,
            title="Починить сборку",
            state="opened",
            web_url=f"{_BASE}/g/app/-/issues/7",
        )
    ]


@pytest.mark.asyncio
async def test_http_error_does_not_repeat_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_gitlab(monkeypatch)
    with respx.mock:
        respx.get(f"{_BASE}/api/v4/issues").mock(
            return_value=httpx.Response(401, json={"message": _TOKEN})
        )
        with pytest.raises(RuntimeError, match="HTTP 401") as caught:
            await collect_issues(FakeRedis(None))
    assert _TOKEN not in str(caught.value)


@pytest.mark.asyncio
async def test_open_merge_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_gitlab(monkeypatch)
    with respx.mock:
        route = respx.get(f"{_BASE}/api/v4/merge_requests").mock(
            return_value=httpx.Response(200, json=[_mr_payload()])
        )
        result = await collect_open_merge_requests(FakeRedis(None))
    assert route.calls[0].request.url.params["state"] == "opened"
    assert route.calls[0].request.url.params["scope"] == "assigned_to_me"
    assert result.merge_requests == [
        OpenMergeRequest(
            id=21,
            iid=4,
            project_id=3,
            title="Черновик",
            state="opened",
            merge_status="can_be_merged",
            source_branch="fix",
            target_branch="main",
            web_url=f"{_BASE}/g/app/-/merge_requests/4",
        )
    ]


@pytest.mark.asyncio
async def test_pipeline_status_for_one_project(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_gitlab(monkeypatch)
    project = {
        "id": 9,
        "path_with_namespace": "group/app",
        "description": "лишнее",
    }
    pipeline = {
        "id": 40,
        "status": "failed",
        "ref": "main",
        "web_url": f"{_BASE}/g/app/-/pipelines/40",
    }
    with respx.mock:
        project_route = respx.get(url__regex=r".*/api/v4/projects/group%2Fapp$").mock(
            return_value=httpx.Response(200, json=project)
        )
        pipeline_route = respx.get(f"{_BASE}/api/v4/projects/9/pipelines").mock(
            return_value=httpx.Response(200, json=[pipeline])
        )
        result = await collect_pipeline_status(FakeRedis("0"), " group/app ")
    assert project_route.called is True
    assert pipeline_route.calls[0].request.url.params["per_page"] == "1"
    assert result.pipelines == [
        PipelineStatus(
            project_id=9,
            project_path="group/app",
            pipeline_id=40,
            status="failed",
            ref="main",
            web_url=f"{_BASE}/g/app/-/pipelines/40",
        )
    ]


@pytest.mark.asyncio
async def test_pipeline_status_without_a_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_gitlab(monkeypatch)
    with respx.mock:
        respx.get(f"{_BASE}/api/v4/projects").mock(
            return_value=httpx.Response(
                200,
                json=[{"id": 9, "path_with_namespace": "group/app"}],
            )
        )
        respx.get(f"{_BASE}/api/v4/projects/9/pipelines").mock(
            return_value=httpx.Response(200, json=[])
        )
        result = await collect_pipeline_status(FakeRedis(None))
    assert result.pipelines == [
        PipelineStatus(
            project_id=9,
            project_path="group/app",
            pipeline_id=None,
            status=None,
            ref=None,
            web_url=None,
        )
    ]


@pytest.mark.asyncio
async def test_recent_commits_summary_keeps_push_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_gitlab(monkeypatch)
    events = [
        {
            "project_id": 9,
            "action_name": "pushed to",
            "created_at": "2026-12-04T10:00:00Z",
            "push_data": {
                "ref": "main",
                "commit_title": "fix",
                "commit_count": 2,
                "commit_to": "abc",
            },
        },
        {"project_id": 9, "action_name": "commented on", "push_data": None},
    ]
    with respx.mock:
        route = respx.get(f"{_BASE}/api/v4/events").mock(
            return_value=httpx.Response(200, json=events)
        )
        result = await collect_recent_commits(FakeRedis("0"))
    assert route.calls[0].request.url.params["action"] == "pushed"
    assert result.commits == [
        CommitSummary(
            project_id=9,
            ref="main",
            title="fix",
            commit_count=2,
            sha="abc",
            created_at="2026-12-04T10:00:00Z",
        )
    ]


@pytest.mark.asyncio
async def test_lifespan_builds_runtime_without_calling_gitlab(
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
        "get_open_merge_requests",
        "get_pipeline_status",
        "get_recent_commits_summary",
    ]


def test_require_gitlab_config_strips_the_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_gitlab(monkeypatch)
    monkeypatch.setenv("GITLAB_URL", f"  {_BASE}/  ")
    monkeypatch.setenv("GITLAB_TOKEN", f"  {_TOKEN}  ")
    assert require_gitlab_config() == (_BASE, _TOKEN)


def test_corp_host_port_becomes_https_and_beats_the_old_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_gitlab(monkeypatch)
    monkeypatch.setenv("GITLAB_URL", _BASE)
    monkeypatch.setenv("GITLAB_TOKEN", "old-token")
    monkeypatch.setenv("GITLAB_FULLADDR_CORP_1", " gitlab.corp.example:8443 ")
    monkeypatch.setenv("GITLAB_API_TOKEN_CORP_1", " corp-token ")
    assert gitlab_base_url("gitlab.corp.example:8443") == "http://gitlab.corp.example:8443"
    assert require_gitlab_config() == ("http://gitlab.corp.example:8443", "corp-token")
    with pytest.raises(RuntimeError, match="host:port"):
        gitlab_base_url("not a host")
