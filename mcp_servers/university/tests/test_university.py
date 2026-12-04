from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
import respx
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from schemas import (
    DeadlineItem,
    GradeItem,
    NewGrades,
    ScheduleItem,
    ScheduleSnapshot,
    UpcomingDeadlines,
)
from server import (
    COOKIE_KEY,
    DEADLINES_CACHE_KEY,
    DEADLINES_PAGE_URL,
    GAME_MODE_KEY,
    GRADES_CACHE_KEY,
    GRADES_PAGE_URL,
    GRADES_PREVIOUS_KEY,
    LOGIN_URL,
    NEW_TASK_PRIORITY,
    NEW_TASK_STATUS,
    POLL_INTERVAL_SECONDS,
    SCHEDULE_API_URL,
    SCHEDULE_CACHE_KEY,
    UNIVERSITY_SOURCE,
    HttpxFetcher,
    Runtime,
    TaskDraft,
    TaskRow,
    UniversitySettings,
    collect_new_grades,
    collect_schedule,
    collect_upcoming_deadlines,
    deadline_drafts,
    drafts_to_insert,
    game_mode_active,
    lifespan,
    login_payload,
    mcp,
    only_new,
    parse_deadlines,
    parse_due,
    parse_grades,
    parse_schedule,
    poll_account,
    register_poll,
    schedule_request_url,
    settings_from_env,
    task_page_urls,
    upcoming_deadlines,
)

_SCHEDULE_URL = "https://university.example/schedule"
_GRADES_URL = "https://university.example/grades"
_DEADLINES_URL = "https://university.example/deadlines"
_NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
_SETTINGS = UniversitySettings(
    schedule_url=_SCHEDULE_URL,
    grades_url=_GRADES_URL,
    deadlines_url="",
)
_WITH_DEADLINES = UniversitySettings(
    schedule_url=_SCHEDULE_URL,
    grades_url=_GRADES_URL,
    deadlines_url=_DEADLINES_URL,
)

_SCHEDULE_HTML = json.dumps(
    [
        {
            "title": "Алгебра",
            "start": "2026-12-01T09:00:00",
            "end": "2026-12-01T10:30:00",
            "description": (
                "<strong>И-1</strong><br>Иванов Иван<br><strong>Лекция</strong><br>ауд. 101"
            ),
            "NewTask": "0",
        }
    ],
    ensure_ascii=False,
)

_ALGEBRA_WHEN = "1 курс. 2025/2026 учебный год; Осенний семестр; Экзамен"
_PHYSICS_WHEN = "1 курс. 2025/2026 учебный год; Осенний семестр; Зачет"

_GRADES_HTML = """
<table>
  <tr><th>1 курс. 2025/2026 учебный год</th></tr>
  <tr><th>Осенний семестр</th></tr>
  <tr><th>№</th><th>Дисциплина</th><th>Тип контроля</th><th>Оценка</th></tr>
  <tr>
    <td class="st-mcell">1</td><td>Алгебра</td>
    <td class="st-mcell">Экзамен</td><td class="st-mark1" colspan="2"><b>5</b></td>
  </tr>
  <tr>
    <td class="st-mcell">2</td><td>Физика</td>
    <td class="st-mcell">Зачет</td><td class="st-mark2" colspan="2"><b>4</b></td>
  </tr>
</table>
<div class="grade">Химия — 3</div>
"""

_DEADLINES_HTML = """
<table>
  <tr><th>Дисциплина</th><td>Алгебра</td></tr>
</table>
<table>
  <tr><th>№</th><th>Файл</th><th>Требуемая дата выполнения задания</th></tr>
  <tr><td>1</td><td>Отчёт</td><td>2026-12-20</td></tr>
  <tr><td>2</td><td>Старое</td><td>2020-01-01</td></tr>
  <tr><td>3</td><td>Без даты</td><td>скоро</td></tr>
</table>
"""

_LESSON_URL = "https://lk.samgtu.ru/distancelearning/distancelearning/view?dlp_id=1"


class FakeRedis:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = {} if values is None else dict(values)
        self.gets: list[str] = []
        self.sets: list[str] = []

    async def get(self, name: str) -> str | None:
        self.gets.append(name)
        return self.values.get(name)

    async def set(self, name: str, value: str) -> None:
        self.sets.append(name)
        self.values[name] = value


class FakeFetcher:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.urls: list[str] = []
        self.cookies: list[dict[str, str]] = []
        self.sessions: list[str] = []

    async def get_text(self, url: str, cookies: dict[str, str]) -> tuple[str, dict[str, str]]:
        self.urls.append(url)
        self.cookies.append(dict(cookies))
        updated = dict(cookies)
        updated["sid"] = "from-fetcher"
        return self.pages.get(url, ""), updated

    async def open_session(self, login: str, password: str) -> dict[str, str]:
        self.sessions.append(login)
        if not password:
            msg = "empty password"
            raise RuntimeError(msg)
        return {"sid": "signed-in"}


class RecordingTasks:
    def __init__(self, existing: set[str] | None = None) -> None:
        self.existing = set() if existing is None else set(existing)
        self.reads = 0
        self.inserted: list[TaskDraft] = []

    async def existing_external_ids(self) -> set[str]:
        self.reads += 1
        return set(self.existing)

    async def insert(self, drafts: list[TaskDraft]) -> None:
        self.inserted.extend(drafts)
        self.existing.update(draft.external_id for draft in drafts)


def test_game_mode_is_active_only_for_one() -> None:
    assert game_mode_active("1") is True
    assert game_mode_active("0") is False
    assert game_mode_active(None) is False


def test_server_does_not_import_core_or_invent_tools() -> None:
    source = Path(__file__).resolve().parents[1].joinpath("server.py").read_text(encoding="utf-8")
    assert "import core" not in source
    assert "from core" not in source
    assert "INSERT" not in source
    assert "register_poll(scheduler, poll_job)" in source
    assert "await poll_account(redis, settings, fetcher, tasks)" in source


def test_parse_schedule_reads_calendar_events() -> None:
    assert parse_schedule(_SCHEDULE_HTML) == [
        ScheduleItem(
            subject="Алгебра",
            when="2026-12-01T09:00:00–2026-12-01T10:30:00",
            room="ауд. 101",
            teacher="Иванов Иван",
        )
    ]
    assert parse_schedule("<div>Алгебра</div>") == []


def test_parse_grades_ignores_text_outside_tables() -> None:
    assert parse_grades(_GRADES_HTML) == [
        GradeItem(subject="Алгебра", grade="5", awarded_on=_ALGEBRA_WHEN),
        GradeItem(subject="Физика", grade="4", awarded_on=_PHYSICS_WHEN),
    ]
    assert parse_grades(_SCHEDULE_HTML) == []


def test_only_new_keeps_grades_absent_from_the_previous_snapshot() -> None:
    previous = [GradeItem(subject="Алгебра", grade="5", awarded_on="2026-12-01")]
    current = [
        previous[0],
        GradeItem(subject="Физика", grade="4", awarded_on="2026-11-02"),
    ]
    assert only_new(current, previous) == [current[1]]
    assert only_new(current, []) == current


def test_models_reject_unknown_fields() -> None:
    with pytest.raises(ValueError):
        ScheduleSnapshot.model_validate(
            {"game_mode": None, "deferred": False, "items": [], "extra": 1}
        )


@pytest.mark.asyncio
async def test_game_mode_does_not_fetch_or_read_the_cache() -> None:
    redis = FakeRedis({"1": "unused", SCHEDULE_CACHE_KEY: "[]", COOKIE_KEY: '{"sid":"old"}'})
    redis.values[GAME_MODE_KEY] = "1"
    fetcher = FakeFetcher(
        {
            _SCHEDULE_URL: _SCHEDULE_HTML,
            _GRADES_URL: _GRADES_HTML,
            _DEADLINES_URL: _DEADLINES_HTML,
        }
    )
    tasks = RecordingTasks()
    outcome = await poll_account(redis, _WITH_DEADLINES, fetcher, tasks, _NOW)
    schedule = await collect_schedule(redis, _WITH_DEADLINES, fetcher, tasks)
    grades = await collect_new_grades(redis, _WITH_DEADLINES, fetcher, tasks)
    deadlines = await collect_upcoming_deadlines(redis, _WITH_DEADLINES, fetcher, tasks, _NOW)
    assert outcome.deferred is True
    assert outcome.fetched is False
    assert schedule == ScheduleSnapshot(game_mode="1", deferred=True, items=None)
    assert grades == NewGrades(game_mode="1", deferred=True, grades=None)
    assert deadlines == UpcomingDeadlines(game_mode="1", deferred=True, deadlines=None)
    assert fetcher.urls == []
    assert redis.sets == []
    assert tasks.reads == 0
    assert tasks.inserted == []
    assert GAME_MODE_KEY in redis.gets
    assert SCHEDULE_CACHE_KEY not in redis.gets
    assert GRADES_CACHE_KEY not in redis.gets
    assert DEADLINES_CACHE_KEY not in redis.gets


@pytest.mark.asyncio
async def test_poll_stores_cookies_schedule_and_new_grades() -> None:
    redis = FakeRedis({GAME_MODE_KEY: "0", COOKIE_KEY: '{"sid":"old"}'})
    fetcher = FakeFetcher({_SCHEDULE_URL: _SCHEDULE_HTML, _GRADES_URL: _GRADES_HTML})
    tasks = RecordingTasks()
    outcome = await poll_account(redis, _SETTINGS, fetcher, tasks)
    grades = await collect_new_grades(redis, _SETTINGS, fetcher, tasks)
    assert outcome.fetched is True
    assert fetcher.cookies[0] == {"sid": "old"}
    assert redis.values[COOKIE_KEY] == '{"sid":"from-fetcher"}'
    assert SCHEDULE_CACHE_KEY in redis.values
    assert grades.deferred is False
    assert grades.grades == []


@pytest.mark.asyncio
async def test_first_snapshot_reports_every_grade_as_new() -> None:
    redis = FakeRedis({GAME_MODE_KEY: "0"})
    fetcher = FakeFetcher({_SCHEDULE_URL: _SCHEDULE_HTML, _GRADES_URL: _GRADES_HTML})
    grades = await collect_new_grades(redis, _SETTINGS, fetcher, RecordingTasks())
    assert grades.grades == [
        GradeItem(subject="Алгебра", grade="5", awarded_on=_ALGEBRA_WHEN),
        GradeItem(subject="Физика", grade="4", awarded_on=_PHYSICS_WHEN),
    ]
    assert redis.values[GRADES_PREVIOUS_KEY] == "[]"


@pytest.mark.asyncio
async def test_second_poll_returns_only_the_grade_that_appeared() -> None:
    redis = FakeRedis({GAME_MODE_KEY: "0"})
    first = FakeFetcher({_SCHEDULE_URL: _SCHEDULE_HTML, _GRADES_URL: _GRADES_HTML})
    await poll_account(redis, _SETTINGS, first, RecordingTasks())
    added = _GRADES_HTML.replace(
        "</table>",
        '<tr><td class="st-mcell">3</td><td>Химия</td><td class="st-mcell">Курсовая</td>'
        '<td class="st-mark3"><b>3</b></td></tr></table>',
    )
    second = FakeFetcher({_SCHEDULE_URL: _SCHEDULE_HTML, _GRADES_URL: added})
    grades = await collect_new_grades(redis, _SETTINGS, second, RecordingTasks())
    assert grades.grades == [
        GradeItem(
            subject="Химия",
            grade="3",
            awarded_on="1 курс. 2025/2026 учебный год; Осенний семестр; Курсовая",
        )
    ]


@pytest.mark.asyncio
async def test_empty_urls_do_not_fetch() -> None:
    redis = FakeRedis({GAME_MODE_KEY: "0"})
    fetcher = FakeFetcher({})
    schedule = await collect_schedule(
        redis,
        UniversitySettings(schedule_url="", grades_url="", deadlines_url=""),
        fetcher,
        RecordingTasks(),
    )
    assert fetcher.urls == []
    assert schedule == ScheduleSnapshot(game_mode="0", deferred=False, items=[])


@pytest.mark.asyncio
async def test_httpx_fetcher_sends_and_stores_cookies() -> None:
    redis = FakeRedis({GAME_MODE_KEY: "0", COOKIE_KEY: '{"sid":"old"}'})

    def schedule(request: httpx.Request) -> httpx.Response:
        assert request.headers["cookie"] == "sid=old"
        return httpx.Response(
            200,
            text=_SCHEDULE_HTML,
            headers={"set-cookie": "sid=new; Path=/"},
        )

    def grades(request: httpx.Request) -> httpx.Response:
        assert request.headers["cookie"] == "sid=new"
        return httpx.Response(200, text=_GRADES_HTML)

    with respx.mock:
        respx.get(_SCHEDULE_URL).mock(side_effect=schedule)
        respx.get(_GRADES_URL).mock(side_effect=grades)
        await poll_account(redis, _SETTINGS, HttpxFetcher(), RecordingTasks())
    assert '"sid":"new"' in redis.values[COOKIE_KEY]


@pytest.mark.asyncio
async def test_scheduler_first_run_is_not_immediate() -> None:
    scheduler = AsyncIOScheduler(timezone="UTC")
    called = False

    async def job() -> None:
        nonlocal called
        called = True

    register_poll(scheduler, job)
    scheduler.start()
    try:
        scheduled = scheduler.get_job("university-poll")
        assert scheduled is not None
        nxt = scheduled.next_run_time
        assert nxt is not None
        assert nxt > datetime.now(UTC)
        assert (nxt - datetime.now(UTC)).total_seconds() > POLL_INTERVAL_SECONDS - 5
    finally:
        scheduler.shutdown(wait=False)
    assert called is False


@pytest.mark.asyncio
async def test_lifespan_does_not_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://personal_os:secret@postgres:5432/personal_os",
    )
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("UNIVERSITY_SCHEDULE_URL", _SCHEDULE_URL)
    monkeypatch.setenv("UNIVERSITY_GRADES_URL", _GRADES_URL)
    with respx.mock:
        route = respx.get(url__regex=r".*").mock(return_value=httpx.Response(500))
        async with lifespan(mcp) as state:
            runtime = state["runtime"]
            assert isinstance(runtime, Runtime)
            scheduled = runtime.scheduler.get_job("university-poll")
            assert scheduled is not None
            assert scheduled.next_run_time is not None
        assert route.called is False


@pytest.mark.asyncio
async def test_tools_are_the_named_university_tools() -> None:
    tools = await mcp.list_tools()
    assert [tool.name for tool in tools] == [
        "get_schedule",
        "get_new_grades",
        "get_upcoming_deadlines",
    ]


def test_parse_due_accepts_iso_and_russian_dates() -> None:
    assert parse_due("2026-12-20") == datetime(2026, 12, 20, tzinfo=UTC)
    assert parse_due("20.12.2026 18:30") == datetime(2026, 12, 20, 18, 30, tzinfo=UTC)
    parsed = parse_due("2026-12-20T18:30:00+04:00")
    assert parsed == datetime.fromisoformat("2026-12-20T18:30:00+04:00")
    assert parse_due("Пн 09:00") is None
    assert parse_due("скоро") is None


def test_parse_deadlines_skips_timetable_and_unparsed_dates() -> None:
    assert parse_deadlines(_SCHEDULE_HTML) == []
    assert parse_deadlines(_DEADLINES_HTML) == [
        DeadlineItem(
            title="Отчёт",
            due_at=datetime(2026, 12, 20, tzinfo=UTC),
            course="Алгебра",
            detail=None,
        ),
        DeadlineItem(
            title="Старое",
            due_at=datetime(2020, 1, 1, tzinfo=UTC),
            course="Алгебра",
            detail=None,
        ),
    ]


def test_task_row_uses_only_erd_columns() -> None:
    names = {column.name for column in TaskRow.__table__.columns}
    assert TaskRow.__tablename__ == "tasks"
    assert names == {
        "id",
        "source",
        "external_id",
        "title",
        "description",
        "status",
        "priority",
        "deadline",
        "metadata",
        "created_at",
    }


def test_drafts_to_insert_skips_existing_and_repeated_ids() -> None:
    item = DeadlineItem(
        title="Отчёт",
        due_at=datetime(2026, 12, 20, tzinfo=UTC),
        course="Алгебра",
        detail="черновик",
    )
    other = DeadlineItem(
        title="Лаба",
        due_at=datetime(2026, 12, 22, tzinfo=UTC),
        course=None,
        detail=None,
    )
    drafts = deadline_drafts([item, item, other])
    assert drafts[0].external_id == drafts[1].external_id
    assert drafts[0].external_id != drafts[2].external_id
    fresh = drafts_to_insert(drafts, {drafts[0].external_id})
    assert [draft.title for draft in fresh] == ["Лаба"]
    assert fresh[0].description == ""
    assert fresh[0].metadata == {"kind": "deadline"}
    kept = deadline_drafts(upcoming_deadlines([item, other], _NOW))
    assert [draft.title for draft in kept] == ["Отчёт", "Лаба"]
    assert deadline_drafts(upcoming_deadlines(parse_deadlines(_DEADLINES_HTML), _NOW))[0].title == (
        "Отчёт"
    )


@pytest.mark.asyncio
async def test_poll_inserts_upcoming_deadlines_once() -> None:
    redis = FakeRedis({GAME_MODE_KEY: "0"})
    fetcher = FakeFetcher({_DEADLINES_URL: _DEADLINES_HTML})
    tasks = RecordingTasks()
    settings = UniversitySettings(schedule_url="", grades_url="", deadlines_url=_DEADLINES_URL)
    await poll_account(redis, settings, fetcher, tasks, _NOW)
    assert tasks.reads == 1
    assert [draft.title for draft in tasks.inserted] == ["Отчёт"]
    assert tasks.inserted[0].deadline == datetime(2026, 12, 20, tzinfo=UTC)
    assert tasks.inserted[0].metadata["course"] == "Алгебра"
    assert tasks.inserted[0].description == "Алгебра"
    second = RecordingTasks(set(tasks.existing))
    await poll_account(redis, settings, fetcher, second, _NOW)
    assert second.reads == 1
    assert second.inserted == []
    shown = await collect_upcoming_deadlines(redis, settings, fetcher, second, _NOW)
    assert shown.deferred is False
    assert shown.deadlines is not None
    assert [item.title for item in shown.deadlines] == ["Отчёт"]
    assert DEADLINES_CACHE_KEY in redis.values


def test_new_task_constants_match_the_erd_status() -> None:
    assert UNIVERSITY_SOURCE == "university"
    assert NEW_TASK_STATUS == "todo"
    assert NEW_TASK_PRIORITY == 1


def test_settings_read_lk_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LK_SAMGTU_LOGIN", "student")
    monkeypatch.setenv("LK_SAMGTU_PASSWORD", "secret")
    settings = settings_from_env()
    assert settings.login == "student"
    assert settings.password == "secret"
    assert settings.schedule_url == SCHEDULE_API_URL
    assert settings.grades_url == GRADES_PAGE_URL
    assert settings.deadlines_url == DEADLINES_PAGE_URL
    assert "login=" not in repr(settings)
    assert "password=" not in repr(settings)


def test_calendar_request_covers_this_month_and_the_next() -> None:
    url = schedule_request_url(SCHEDULE_API_URL, _NOW)
    assert url == (
        "https://lk.samgtu.ru/api/common/distancelearning"
        "?start=2026-12-01T00:00:00&end=2027-02-01T00:00:00"
    )
    assert schedule_request_url(_SCHEDULE_URL, _NOW) == _SCHEDULE_URL


def test_task_pages_keep_lessons_that_have_an_assignment() -> None:
    body = json.dumps(
        [
            {
                "title": "Алгебра",
                "start": "2026-12-01T09:00:00",
                "NewTask": "1",
                "description": "",
                "url": _LESSON_URL,
            },
            {
                "title": "Физика",
                "start": "2026-12-02T09:00:00",
                "NewTask": "0",
                "description": "<p>обычная пара</p>",
                "url": "https://lk.samgtu.ru/distancelearning/distancelearning/view?dlp_id=2",
            },
        ]
    )
    assert task_page_urls(body) == [_LESSON_URL]


def test_login_payload_uses_the_form_fields() -> None:
    html = """
    <form id="login-form" action="/site/login" method="post">
      <input type="hidden" name="_csrf" value="token">
      <input type="text" name="LoginForm[username]">
      <input type="password" name="LoginForm[password]">
      <input type="hidden" name="LoginForm[rememberMe]" value="0">
      <input type="checkbox" name="LoginForm[rememberMe]" value="1">
    </form>
    """
    action, payload = login_payload(html, "https://lk.samgtu.ru/site/login", "student", "secret")
    assert action == "https://lk.samgtu.ru/site/login"
    assert payload["LoginForm[username]"] == "student"
    assert payload["LoginForm[password]"] == "secret"
    assert payload["_csrf"] == "token"
    assert payload["LoginForm[rememberMe]"] == "0"


@pytest.mark.asyncio
async def test_open_session_posts_login_form() -> None:
    html = """
    <form id="login-form" action="/site/login" method="post">
      <input type="hidden" name="_csrf" value="token">
      <input type="text" name="LoginForm[username]">
      <input type="password" name="LoginForm[password]">
      <input type="hidden" name="LoginForm[rememberMe]" value="0">
    </form>
    """

    def posted(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        assert form["LoginForm[username]"] == ["student"]
        assert form["LoginForm[password]"] == ["secret"]
        assert form["_csrf"] == ["token"]
        return httpx.Response(200, text="<html><body>cabinet</body></html>")

    with respx.mock:
        respx.get(LOGIN_URL).mock(return_value=httpx.Response(200, text=html))
        respx.post(LOGIN_URL).mock(side_effect=posted)
        cookies = await HttpxFetcher().open_session("student", "secret")
    assert "secret" not in "".join(cookies.values())


@pytest.mark.asyncio
async def test_poll_logs_in_and_opens_lesson_pages() -> None:
    calendar = json.dumps(
        [
            {
                "title": "Алгебра",
                "start": "2026-12-01T09:00:00",
                "end": "2026-12-01T10:30:00",
                "description": "<p>Новое задание</p>",
                "NewTask": "0",
                "url": _LESSON_URL,
            }
        ],
        ensure_ascii=False,
    )
    redis = FakeRedis({GAME_MODE_KEY: "0"})
    fetcher = FakeFetcher({_SCHEDULE_URL: calendar, _LESSON_URL: _DEADLINES_HTML})
    settings = UniversitySettings(
        schedule_url=_SCHEDULE_URL,
        grades_url="",
        deadlines_url=DEADLINES_PAGE_URL,
        login="student",
        password="secret",
    )
    tasks = RecordingTasks()
    await poll_account(redis, settings, fetcher, tasks, _NOW)
    assert fetcher.sessions == ["student"]
    assert fetcher.urls == [_SCHEDULE_URL, _LESSON_URL]
    assert fetcher.cookies[0] == {"sid": "signed-in"}
    assert [draft.title for draft in tasks.inserted] == ["Отчёт"]
