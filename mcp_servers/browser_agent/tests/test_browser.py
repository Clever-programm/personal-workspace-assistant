from __future__ import annotations

import sys
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
import respx

from schemas import PENDING_CONFIRMATION, FormField, SessionState
from server import (
    HACKATHON_SOURCE,
    REDACTED,
    TASK_STATUS,
    HttpxVault,
    PlannedFill,
    PortfolioHit,
    ProfileLoad,
    ProfileView,
    ResumeFile,
    ResumeLoad,
    Runtime,
    SearchLoad,
    TaskDraft,
    fill_registration,
    game_mode_active,
    lifespan,
    mask_for_log,
    mcp,
    plan_fills,
    submit_saved_session,
    task_draft,
)

USER = UUID("00000000-0000-0000-0000-000000000001")
NOW = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)
EMAIL = "ivan@example.com"
RESUME = b"RESUME-BYTES"


class FakeRedis:
    def __init__(self, game_mode: str | None) -> None:
        self.game_mode = game_mode
        self.values: dict[str, str] = {}

    async def get(self, name: str) -> str | None:
        if name == "GAME_MODE":
            return self.game_mode
        return self.values.get(name)

    async def set(self, name: str, value: str) -> None:
        self.values[name] = value

    async def delete(self, name: str) -> None:
        self.values.pop(name, None)


class FakeVault:
    def __init__(
        self,
        profile: ProfileView | None,
        hits: list[PortfolioHit],
        resume: ResumeFile | None,
        *,
        deferred: bool = False,
        ambiguous: bool = False,
    ) -> None:
        self._profile = profile
        self._hits = hits
        self._resume = resume
        self._deferred = deferred
        self._ambiguous = ambiguous
        self.queries: list[str] = []
        self.calls = 0

    async def load_profile(self) -> ProfileLoad:
        self.calls += 1
        return ProfileLoad(
            deferred=self._deferred,
            ambiguous=self._ambiguous,
            profile=None if self._deferred else self._profile,
        )

    async def search(self, query: str) -> SearchLoad:
        self.calls += 1
        self.queries.append(query)
        return SearchLoad(deferred=self._deferred, hits=[] if self._deferred else self._hits)

    async def resume(self) -> ResumeLoad:
        self.calls += 1
        return ResumeLoad(deferred=self._deferred, resume=None if self._deferred else self._resume)


class FakePage:
    def __init__(self, fields: list[FormField], fail_submit: bool = False) -> None:
        self._fields = fields
        self.fail_submit = fail_submit
        self.opened: list[str] = []
        self.fills: list[tuple[str, str]] = []
        self.files: list[tuple[str, str, bytes]] = []
        self.submitted = False
        self.closed = False

    async def open(self, url: str) -> str:
        self.opened.append(url)
        return "Хакатон"

    async def fields(self) -> list[FormField]:
        return list(self._fields)

    async def fill(self, selector: str, value: str) -> None:
        self.fills.append((selector, value))

    async def choose(self, selector: str, value: str) -> None:
        self.fills.append((selector, value))

    async def attach(self, selector: str, filename: str, content: bytes) -> None:
        self.files.append((selector, filename, content))

    async def screenshot(self) -> bytes:
        return b"PNG-MARKER"

    async def dump_state(self) -> dict[str, Any]:
        return {"cookies": [], "origins": []}

    async def restore(self, url: str, state: dict[str, Any]) -> None:
        self.opened.append(url)
        assert isinstance(state, dict)

    async def click_submit(self) -> None:
        if self.fail_submit:
            msg = "Кнопка отправки не найдена"
            raise RuntimeError(msg)
        self.submitted = True

    async def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, page: FakePage) -> None:
        self.page = page
        self.calls = 0

    def open_session(self) -> FakePage:
        self.calls += 1
        return self.page


class MemoryTasks:
    def __init__(self) -> None:
        self.rows: list[tuple[UUID, TaskDraft]] = []

    async def add(self, draft: TaskDraft) -> UUID:
        item_id = UUID("00000000-0000-0000-0000-0000000000aa")
        self.rows.append((item_id, draft))
        return item_id


def _profile() -> ProfileView:
    return ProfileView(
        user_id=USER,
        full_name="Иван Иванов",
        birth_date="2000-01-02",
        phone="+7000",
        email=EMAIL,
        telegram_handle="@ivan",
        github_url="https://github.com/ivan",
        university="СамГТУ",
        faculty_and_group="ФИТ-1",
        t_shirt_size="L",
        skills_matrix={"python": "mid"},
    )


def _fields() -> list[FormField]:
    return [
        FormField(name="email", tag="input", input_type="email", label="Почта"),
        FormField(name="why", tag="textarea", label="Почему вы"),
        FormField(name="cv", tag="input", input_type="file", label="Резюме", required=True),
        FormField(name="extra", tag="input", input_type="file", label="Прочее", required=False),
        FormField(name="password", tag="input", input_type="password", label="Пароль"),
        FormField(name="go", tag="input", input_type="submit", label="Отправить"),
        FormField(
            name="size",
            tag="select",
            label="Футболка",
            options=["M", "L"],
        ),
    ]


def _hits() -> list[PortfolioHit]:
    return [PortfolioHit("Поиск", "автор", "Сделал поиск по документам", 0.8)]


def test_game_mode_flag() -> None:
    assert game_mode_active("1") is True
    assert game_mode_active("0") is False


def test_plan_maps_profile_portfolio_and_required_resume() -> None:
    planned, missing = plan_fills(_fields(), _profile(), _hits(), ResumeFile("cv.pdf", RESUME))
    kinds = {(item.selector, item.kind, item.value) for item in planned}
    assert ('input[name="email"]', "text", EMAIL) in kinds
    assert ('select[name="size"]', "select", "L") in kinds
    text = [item for item in planned if item.selector == 'textarea[name="why"]']
    assert text and "Сделал поиск по документам" in text[0].value
    files = [item for item in planned if item.kind == "file"]
    assert len(files) == 1
    assert files[0].filename == "cv.pdf"
    assert files[0].content == RESUME
    assert missing is False
    assert all(item.selector != 'input[name="password"]' for item in planned)
    assert all(item.selector != 'input[name="go"]' for item in planned)
    assert all(item.selector != 'input[name="extra"]' for item in planned)


def test_missing_required_resume_is_flagged() -> None:
    _planned, missing = plan_fills(_fields(), _profile(), _hits(), None)
    assert missing is True


def test_screenshot_is_masked() -> None:
    masked = mask_for_log({"screenshot_base64": "PNG-MARKER", "status": PENDING_CONFIRMATION})
    assert isinstance(masked, dict)
    assert masked["screenshot_base64"] == REDACTED
    assert "PNG-MARKER" not in str(masked)


@pytest.mark.asyncio
async def test_fill_waits_for_confirmation_and_does_not_store_profile() -> None:
    page = FakePage(_fields())
    factory = FakeFactory(page)
    redis = FakeRedis(None)
    vault = FakeVault(_profile(), _hits(), ResumeFile("cv.pdf", RESUME))
    result = await fill_registration(
        redis,
        vault,
        factory,
        "https://hack.example/form",
        "коротко о себе",
        NOW,
    )
    assert result.status == PENDING_CONFIRMATION
    assert result.session_id is not None
    assert result.resume_attached is True
    assert result.screenshot_base64 is not None
    assert page.submitted is False
    assert page.closed is True
    stored = redis.values[f"browser:session:{result.session_id}"]
    assert EMAIL not in stored
    assert "RESUME-BYTES" not in stored
    assert "Иван Иванов" not in stored
    assert "Почему вы" in vault.queries[0]


@pytest.mark.asyncio
async def test_game_mode_does_not_open_the_browser() -> None:
    page = FakePage(_fields())
    factory = FakeFactory(page)
    vault = FakeVault(_profile(), _hits(), None)
    result = await fill_registration(
        FakeRedis("1"),
        vault,
        factory,
        "https://hack.example/form",
        "",
        NOW,
    )
    assert result.deferred is True
    assert result.status is None
    assert factory.calls == 0
    assert vault.calls == 0
    assert page.submitted is False


@pytest.mark.asyncio
async def test_ambiguous_profile_does_not_save_a_session() -> None:
    page = FakePage(_fields())
    redis = FakeRedis(None)
    result = await fill_registration(
        redis,
        FakeVault(None, [], None, ambiguous=True),
        FakeFactory(page),
        "https://hack.example/form",
        "",
        NOW,
    )
    assert result.status is None
    assert result.detail == "профилей больше одного"
    assert redis.values == {}
    assert page.submitted is False
    assert page.closed is True


@pytest.mark.asyncio
async def test_confirm_submits_and_writes_a_task() -> None:
    page = FakePage(_fields())
    redis = FakeRedis(None)
    state = SessionState(
        url="https://hack.example/form",
        title="Хакатон",
        extra_instructions="коротко",
        storage_state={"cookies": [], "origins": []},
        created_at=NOW,
    )
    session_id = "00000000-0000-0000-0000-0000000000bb"
    redis.values[f"browser:session:{session_id}"] = state.model_dump_json()
    tasks = MemoryTasks()
    result = await submit_saved_session(redis, FakeFactory(page), tasks, session_id, NOW)
    assert result.submitted is True
    assert page.submitted is True
    assert f"browser:session:{session_id}" not in redis.values
    assert tasks.rows
    draft = tasks.rows[0][1]
    assert draft.source == HACKATHON_SOURCE
    assert draft.status == TASK_STATUS
    assert draft.status != PENDING_CONFIRMATION
    assert draft.external_id == session_id
    assert draft.metadata["kind"] == "registration_form"
    assert EMAIL not in draft.description
    built = task_draft(state, session_id, NOW)
    assert built.priority == 1
    assert built.deadline == NOW


@pytest.mark.asyncio
async def test_confirm_during_game_mode_does_not_click() -> None:
    page = FakePage(_fields())
    factory = FakeFactory(page)
    result = await submit_saved_session(FakeRedis("1"), factory, MemoryTasks(), "not-used", NOW)
    assert result.deferred is True
    assert factory.calls == 0
    assert page.submitted is False


@pytest.mark.asyncio
async def test_missing_submit_button_keeps_the_session() -> None:
    page = FakePage(_fields(), fail_submit=True)
    redis = FakeRedis(None)
    state = SessionState(
        url="https://hack.example/form",
        title="Хакатон",
        extra_instructions="",
        storage_state={"cookies": [], "origins": []},
        created_at=NOW,
    )
    session_id = "00000000-0000-0000-0000-0000000000cc"
    key = f"browser:session:{session_id}"
    redis.values[key] = state.model_dump_json()
    tasks = MemoryTasks()
    with pytest.raises(RuntimeError, match="Кнопка отправки"):
        await submit_saved_session(redis, FakeFactory(page), tasks, session_id, NOW)
    assert key in redis.values
    assert tasks.rows == []
    assert page.closed is True


@pytest.mark.asyncio
async def test_vault_http_profile_and_resume() -> None:
    profile = {
        "user_id": str(USER),
        "full_name": "Иван Иванов",
        "birth_date": "2000-01-02",
        "phone": "+7000",
        "email": EMAIL,
        "telegram_handle": "@ivan",
        "github_url": "https://github.com/ivan",
        "university": "СамГТУ",
        "faculty_and_group": "ФИТ-1",
        "t_shirt_size": "L",
        "skills_matrix": {"python": "mid"},
    }
    client = HttpxVault("http://mcp-vault:8000")
    with respx.mock:
        respx.get("http://mcp-vault:8000/internal/profile").mock(
            return_value=httpx.Response(200, json={"deferred": False, "profile": profile})
        )
        loaded = await client.load_profile()
        respx.post("http://mcp-vault:8000/internal/portfolio/search").mock(
            return_value=httpx.Response(
                200,
                json={
                    "deferred": False,
                    "hits": [
                        {
                            "project_name": "Поиск",
                            "role": "автор",
                            "description": "Сделал поиск",
                            "score": 0.4,
                        }
                    ],
                },
            )
        )
        found = await client.search("почему")
        respx.get("http://mcp-vault:8000/internal/resume").mock(
            return_value=httpx.Response(404, json={"deferred": False, "resume": None})
        )
        resume = await client.resume()
    assert loaded.profile is not None
    assert loaded.profile.email == EMAIL
    assert found.hits[0].description == "Сделал поиск"
    assert resume.resume is None


@pytest.mark.asyncio
async def test_vault_http_ambiguous_profile() -> None:
    client = HttpxVault("http://mcp-vault:8000")
    with respx.mock:
        respx.get("http://mcp-vault:8000/internal/profile").mock(
            return_value=httpx.Response(
                409, json={"deferred": False, "detail": "профилей больше одного"}
            )
        )
        loaded = await client.load_profile()
    assert loaded.ambiguous is True
    assert loaded.profile is None


def test_import_does_not_load_playwright() -> None:
    assert mcp.name == "mcp-browser-agent"
    assert "playwright" not in sys.modules


@pytest.mark.asyncio
async def test_lifespan_does_not_open_a_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://personal_os:secret@postgres:5432/personal_os",
    )
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("VAULT_BASE_URL", "http://mcp-vault:8000")
    async with lifespan(mcp) as state:
        assert isinstance(state["runtime"], Runtime)
    assert "playwright" not in sys.modules


@pytest.mark.asyncio
async def test_tools_are_registered() -> None:
    tools = await mcp.list_tools()
    names = sorted(tool.name for tool in tools)
    assert names == ["confirm_and_submit", "fill_registration_form"]


def test_planned_fill_is_a_value_object() -> None:
    item = PlannedFill("input[name=email]", "text", EMAIL, "", b"")
    assert item.value == EMAIL
