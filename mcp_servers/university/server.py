"""mcp-university: асинхронный разбор личного кабинета и фоновый обход.

Образ копирует только ``server.py`` и ``schemas.py``, поэтому модуль не импортирует ``core/``.
Cookie сессии лежат в Redis. Планировщик APScheduler перед каждым обходом читает ``GAME_MODE``
и при значении ``1`` не открывает сайт и не трогает PostgreSQL.

Дедлайны пишутся в существующую таблицу ``tasks`` теми колонками, которые задаёт ERD.
Повтор того же ``source`` и ``external_id`` новую строку не создаёт.
Вход — форма ``/site/login`` (поля ``LoginForm[username]`` и ``LoginForm[password]``).
Логин и пароль читаются из ``LK_SAMGTU_LOGIN`` и ``LK_SAMGTU_PASSWORD``.
Расписание — JSON календаря ``/api/common/distancelearning``. Оценки — таблица
``/learning/studentprogress/view``. Дедлайн — колонка «Требуемая дата выполнения задания»
на странице занятия. Скачивание методичек отдельным инструментом не сделано.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Protocol
from urllib.parse import urljoin, urlparse, urlunparse
from uuid import UUID, uuid4

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from bs4 import BeautifulSoup
from bs4.element import Tag
from fastmcp import FastMCP
from fastmcp.server.context import Context
from redis.asyncio import Redis
from sqlalchemy import DateTime, Integer, String, Text, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from schemas import (
    DeadlineItem,
    GameModeReading,
    GradeItem,
    NewGrades,
    ScheduleItem,
    ScheduleSnapshot,
    UpcomingDeadlines,
)

GAME_MODE_KEY = "GAME_MODE"
COOKIE_KEY = "university:cookies"
SCHEDULE_CACHE_KEY = "university:schedule"
GRADES_CACHE_KEY = "university:grades"
GRADES_PREVIOUS_KEY = "university:grades:previous"
DEADLINES_CACHE_KEY = "university:deadlines"
UNIVERSITY_SOURCE = "university"
LOGIN_URL = "http://lk.samgtu.ru/site/login"
SCHEDULE_API_URL = "https://lk.samgtu.ru/api/common/distancelearning"
GRADES_PAGE_URL = "https://lk.samgtu.ru/learning/studentprogress/view"
DEADLINES_PAGE_URL = "https://lk.samgtu.ru/distancelearning/distancelearning/view"
_SCHEDULE_API_PATH = "/api/common/distancelearning"
_LESSON_PATH = "/distancelearning/distancelearning/view"
_SITE_HOST = "lk.samgtu.ru"
_SAMARA = timezone(timedelta(hours=4))
# ERD перечисляет status todo. Шкала priority в диаграмме не задана: новая строка получает 1.
NEW_TASK_STATUS = "todo"
NEW_TASK_PRIORITY = 1
_ASYNCPG_PREFIX = "postgresql+asyncpg://"
_DEFAULT_REDIS_URL = "redis://redis:6379/0"
# SPEC.md период обхода не задаёт. Пятнадцать минут — пауза между запросами к кабинету.
POLL_INTERVAL_SECONDS = 900
_POLL_JOB_ID = "university-poll"

_RU_DUE = re.compile(r"^(\d{2})\.(\d{2})\.(\d{4})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?$")
_NAME = re.compile(r"^[А-ЯЁ][а-яё]+(?:\s+[А-ЯЁ][а-яё]+){1,3}$")


class RedisStore(Protocol):
    """Чтение и запись строк. ``decode_responses`` включён у боевого клиента."""

    async def get(self, name: str) -> str | None: ...

    async def set(self, name: str, value: str) -> None: ...


class PageFetcher(Protocol):
    """GET страницы кабинета и вход по форме. Cookie наружу — словарь имён."""

    async def get_text(self, url: str, cookies: dict[str, str]) -> tuple[str, dict[str, str]]: ...

    async def open_session(self, login: str, password: str) -> dict[str, str]: ...


@dataclass(frozen=True)
class TaskDraft:
    """Поля новой строки ``tasks``. Имена совпадают с колонками ERD, кроме id и created_at."""

    external_id: str
    title: str
    description: str
    deadline: datetime
    metadata: dict[str, str]


class TaskStore(Protocol):
    """Уже лежащие в ``tasks`` внешние идентификаторы и вставка только новых."""

    async def existing_external_ids(self) -> set[str]: ...

    async def insert(self, drafts: list[TaskDraft]) -> None: ...


@dataclass(frozen=True)
class UniversitySettings:
    """Адреса кабинета СамГТУ и пара логин/пароль.

    Пустой URL — эту страницу не запрашивать. Пустой пароль — вход не выполняется,
    ходят только уже лежащие в Redis cookie. Значения логина и пароля в repr не попадают.
    """

    schedule_url: str
    grades_url: str
    deadlines_url: str
    login: str = field(default="", repr=False)
    password: str = field(default="", repr=False)


class Runtime:
    """Клиенты, которые lifespan отдаёт инструменту."""

    def __init__(
        self,
        redis: RedisStore,
        session_factory: async_sessionmaker[AsyncSession],
        settings: UniversitySettings,
        fetcher: PageFetcher,
        scheduler: AsyncIOScheduler,
        tasks: TaskStore,
    ) -> None:
        self.redis = redis
        self.session_factory = session_factory
        self.settings = settings
        self.fetcher = fetcher
        self.scheduler = scheduler
        self.tasks = tasks


@dataclass(frozen=True)
class PollOutcome:
    game_mode: str | None
    deferred: bool
    fetched: bool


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


def settings_from_env() -> UniversitySettings:
    """Адреса кабинета заданы кодом. Учётные данные — только две переменные окружения."""

    return UniversitySettings(
        schedule_url=SCHEDULE_API_URL,
        grades_url=GRADES_PAGE_URL,
        deadlines_url=DEADLINES_PAGE_URL,
        login=os.environ.get("LK_SAMGTU_LOGIN", "").strip(),
        password=os.environ.get("LK_SAMGTU_PASSWORD", "").strip(),
    )


def open_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(require_database_url(database_url), pool_pre_ping=True)


def open_redis(url: str) -> Redis:
    return Redis.from_url(url, decode_responses=True)


class TaskTable(DeclarativeBase):
    """Отдельная metadata. ``create_all`` не вызывается: таблица уже есть в PostgreSQL."""


class TaskRow(TaskTable):
    """Строка ``tasks``. Набор колонок — тот же, что в ``core/db/models.py``."""

    __tablename__ = "tasks"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    source: Mapped[str] = mapped_column(String, nullable=False)
    external_id: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    metadata_: Mapped[dict[str, str]] = mapped_column("metadata", JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AsyncRedisReader:
    """Строковые ключи Redis. Значение, которое не строка, наружу не отдаётся."""

    def __init__(self, client: Redis) -> None:
        self._client = client

    async def get(self, name: str) -> str | None:
        value: object = await self._client.get(name)
        if isinstance(value, str) or value is None:
            return value
        return None

    async def set(self, name: str, value: str) -> None:
        await self._client.set(name, value)

    async def aclose(self) -> None:
        await self._client.aclose()


def _cookie_map(cookies: httpx.Cookies) -> dict[str, str]:
    """Одно значение на имя. Cookie с доменом (ответ сайта) важнее отправленной."""

    chosen: dict[str, tuple[int, str]] = {}
    for cookie in cookies.jar:
        name = cookie.name
        value = cookie.value
        if name is None or value is None:
            continue
        score = 1 if cookie.domain else 0
        previous = chosen.get(name)
        if previous is None or score >= previous[0]:
            chosen[name] = (score, value)
    return {name: item[1] for name, item in chosen.items()}


class HttpxFetcher:
    """GET страницы и POST формы входа. Тело запроса и cookie в журнал не пишутся."""

    async def get_text(self, url: str, cookies: dict[str, str]) -> tuple[str, dict[str, str]]:
        async with httpx.AsyncClient(
            cookies=cookies,
            follow_redirects=True,
            timeout=30.0,
            headers={"User-Agent": "personal-workspace-assistant/university"},
        ) as client:
            response = await client.get(url)
            if response.status_code >= 400:
                msg = f"Личный кабинет ответил {response.status_code}"
                raise RuntimeError(msg)
            return response.text, _cookie_map(client.cookies)

    async def open_session(self, login: str, password: str) -> dict[str, str]:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=30.0,
            headers={"User-Agent": "personal-workspace-assistant/university"},
        ) as client:
            page = await client.get(LOGIN_URL)
            if page.status_code >= 400:
                msg = f"Страница входа ответила {page.status_code}"
                raise RuntimeError(msg)
            action, payload = login_payload(page.text, str(page.url), login, password)
            response = await client.post(action, data=payload)
            if response.status_code >= 400:
                msg = f"Вход в кабинет ответил {response.status_code}"
                raise RuntimeError(msg)
            if is_login_page(response.text):
                msg = "Личный кабинет не принял вход"
                raise RuntimeError(msg)
            return _cookie_map(client.cookies)


def _display(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


def is_login_page(html: str) -> bool:
    return 'id="login-form"' in html or "id='login-form'" in html


def login_payload(
    html: str, page_url: str, username: str, password: str
) -> tuple[str, dict[str, str]]:
    """Адрес POST и поля формы. Значение скрытого поля уходит в теле запроса."""

    soup = BeautifulSoup(html, "html.parser")
    form = soup.find("form", id="login-form")
    if not isinstance(form, Tag):
        msg = "На странице входа нет формы"
        raise RuntimeError(msg)
    raw_action = form.get("action")
    action = raw_action if isinstance(raw_action, str) and raw_action else page_url
    payload: dict[str, str] = {}
    for node in form.find_all("input"):
        if not isinstance(node, Tag):
            continue
        name = node.get("name")
        if not isinstance(name, str) or not name:
            continue
        kind = node.get("type")
        field_type = kind.casefold() if isinstance(kind, str) else "text"
        if field_type in ("submit", "checkbox"):
            continue
        raw_value = node.get("value")
        value = raw_value if isinstance(raw_value, str) else ""
        if name == "LoginForm[username]":
            payload[name] = username
        elif name == "LoginForm[password]":
            payload[name] = password
        else:
            payload[name] = value
    if "LoginForm[username]" not in payload or "LoginForm[password]" not in payload:
        msg = "На странице входа нет полей логина и пароля"
        raise RuntimeError(msg)
    return urljoin(page_url, action), payload


def _calendar_bounds(now: datetime) -> tuple[str, str]:
    """Текущий и следующий месяц по самарскому времени. Формат, который принимает календарь."""

    local = now.astimezone(_SAMARA)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month = start.month + 2
    year = start.year + (month - 1) // 12
    end = start.replace(year=year, month=(month - 1) % 12 + 1)
    stamp = "%Y-%m-%dT%H:%M:%S"
    return start.strftime(stamp), end.strftime(stamp)


def schedule_request_url(base: str, now: datetime) -> str:
    """К API календаря добавляет start и end. Остальные адреса не меняет."""

    parsed = urlparse(base)
    if parsed.path.rstrip("/") != _SCHEDULE_API_PATH:
        return base
    start, end = _calendar_bounds(now)
    return urlunparse(parsed._replace(query=f"start={start}&end={end}"))


def uses_lesson_pages(url: str) -> bool:
    return urlparse(url).path.rstrip("/") == _LESSON_PATH


def _description_bits(html: str) -> tuple[str | None, str | None]:
    soup = BeautifulSoup(html, "html.parser")
    teachers: list[str] = []
    room: str | None = None
    for text in soup.stripped_strings:
        if re.search(r"ауд|кабинет|online|онлайн", text, re.IGNORECASE):
            if room is None:
                room = text
            continue
        if _NAME.fullmatch(text):
            teachers.append(text)
    teacher = ", ".join(teachers) if teachers else None
    return teacher, room


def _event_when(start: str, end: str) -> str:
    if end and end != start:
        return f"{start}–{end}"
    return start


def parse_schedule(body: str) -> list[ScheduleItem]:
    """События календаря: title, start, end и текст description."""

    try:
        payload: object = json.loads(body)
    except ValueError:
        return []
    if not isinstance(payload, list):
        return []
    items: list[ScheduleItem] = []
    for raw in payload:
        if not isinstance(raw, dict):
            continue
        title = raw.get("title")
        start = raw.get("start")
        if not isinstance(title, str) or not title.strip() or not isinstance(start, str):
            continue
        end = raw.get("end")
        description = raw.get("description")
        teacher, room = _description_bits(description if isinstance(description, str) else "")
        items.append(
            ScheduleItem(
                subject=title.strip(),
                when=_event_when(start, end if isinstance(end, str) else ""),
                room=room,
                teacher=teacher,
            )
        )
    return items


def task_page_urls(body: str) -> list[str]:
    """Страницы занятий, у которых в календаре отмечено задание."""

    try:
        payload: object = json.loads(body)
    except ValueError:
        return []
    if not isinstance(payload, list):
        return []
    found: list[str] = []
    seen: set[str] = set()
    for raw in payload:
        if not isinstance(raw, dict):
            continue
        description = raw.get("description")
        text = description.casefold() if isinstance(description, str) else ""
        if str(raw.get("NewTask") or "") != "1" and "задани" not in text:
            continue
        raw_url = raw.get("url")
        if not isinstance(raw_url, str) or not raw_url:
            continue
        absolute = urljoin(f"https://{_SITE_HOST}/", raw_url)
        parsed = urlparse(absolute)
        if parsed.netloc != _SITE_HOST or parsed.path.rstrip("/") != _LESSON_PATH:
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        found.append(absolute)
    return found


def parse_grades(html: str) -> list[GradeItem]:
    """Строки успеваемости: дисциплина, тип контроля и ячейка оценки ``st-mark``."""

    soup = BeautifulSoup(html, "html.parser")
    year: str | None = None
    semester: str | None = None
    items: list[GradeItem] = []
    for row in soup.find_all("tr"):
        if not isinstance(row, Tag):
            continue
        headers = [cell for cell in row.find_all("th") if isinstance(cell, Tag)]
        cells = [cell for cell in row.find_all("td") if isinstance(cell, Tag)]
        if headers and not cells:
            text = _display(" ".join(cell.get_text(" ", strip=True) for cell in headers))
            folded = text.casefold()
            if "учебный год" in folded:
                year = text
            elif "семестр" in folded:
                semester = text
            continue
        mark = next((cell for cell in cells if _has_class(cell, "st-mark")), None)
        if mark is None or len(cells) < 4:
            continue
        subject = _display(cells[1].get_text(" ", strip=True))
        control = _display(cells[2].get_text(" ", strip=True))
        grade = _display(mark.get_text(" ", strip=True))
        if not subject or not grade:
            continue
        awarded = "; ".join(part for part in (year, semester, control) if part)
        items.append(GradeItem(subject=subject, grade=grade, awarded_on=awarded or None))
    return items


def parse_due(text: str) -> datetime | None:
    """Момент из ячейки. Без календарной даты возвращает ``None``."""

    raw = text.strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is not None:
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed
    match = _RU_DUE.fullmatch(raw)
    if match is None:
        return None
    day, month, year, hour, minute, second = match.groups()
    try:
        return datetime(
            int(year),
            int(month),
            int(day),
            int(hour or 0),
            int(minute or 0),
            int(second or 0),
            tzinfo=UTC,
        )
    except ValueError:
        return None


def _direct_rows(table: Tag) -> list[Tag]:
    rows: list[Tag] = []
    for child in table.children:
        if not isinstance(child, Tag):
            continue
        if child.name == "tr":
            rows.append(child)
        elif child.name in ("thead", "tbody", "tfoot"):
            for row in child.find_all("tr", recursive=False):
                if isinstance(row, Tag):
                    rows.append(row)
    return rows


def _has_class(cell: Tag, prefix: str) -> bool:
    raw = cell.get("class")
    classes = raw if isinstance(raw, list) else []
    return any(isinstance(name, str) and name.startswith(prefix) for name in classes)


def _row_text(cells: list[Tag]) -> list[str]:
    return [_display(cell.get_text(" ", strip=True)) for cell in cells]


def parse_deadlines(html: str) -> list[DeadlineItem]:
    """Таблица занятия с колонкой «Требуемая дата выполнения задания».

    Дисциплина берётся из строки, где заголовок — «Дисциплина». Дату, которую
    ``parse_due`` не читает, строка пропускает.
    """

    soup = BeautifulSoup(html, "html.parser")
    course: str | None = None
    items: list[DeadlineItem] = []
    for table in soup.find_all("table"):
        if not isinstance(table, Tag):
            continue
        header: list[str] | None = None
        for row in _direct_rows(table):
            if not isinstance(row, Tag):
                continue
            headers = [cell for cell in row.find_all("th") if isinstance(cell, Tag)]
            cells = [cell for cell in row.find_all("td") if isinstance(cell, Tag)]
            labels = [text.casefold() for text in _row_text(headers)]
            values = _row_text(cells)
            if labels == ["дисциплина"] and values:
                course = values[0] or None
                continue
            if header is None:
                if any("выполнения задания" in label for label in labels):
                    header = labels
                continue
            if len(values) < len(header):
                continue
            indexed = dict(zip(header, values, strict=False))
            raw_due = indexed.get("требуемая дата выполнения задания", "")
            title = indexed.get("файл", "") or "Задание"
            due_at = parse_due(raw_due)
            if due_at is None or not title:
                continue
            items.append(DeadlineItem(title=title, due_at=due_at, course=course, detail=None))
    return items


def _dump(items: list[ScheduleItem] | list[GradeItem] | list[DeadlineItem]) -> str:
    return json.dumps(
        [item.model_dump(mode="json") for item in items],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _load_rows(raw: str | None, what: str) -> list[object]:
    if raw is None:
        return []
    try:
        payload: object = json.loads(raw)
    except ValueError as exc:
        msg = f"university {what} cache is not JSON"
        raise RuntimeError(msg) from exc
    if not isinstance(payload, list):
        msg = f"university {what} cache is not a list"
        raise RuntimeError(msg)
    return list(payload)


def load_schedule(raw: str | None) -> list[ScheduleItem]:
    return [ScheduleItem.model_validate(row) for row in _load_rows(raw, "schedule")]


def load_grades(raw: str | None) -> list[GradeItem]:
    return [GradeItem.model_validate(row) for row in _load_rows(raw, "grades")]


def load_deadlines(raw: str | None) -> list[DeadlineItem]:
    return [DeadlineItem.model_validate(row) for row in _load_rows(raw, "deadlines")]


def decode_cookies(raw: str | None) -> dict[str, str]:
    if raw is None or raw == "":
        return {}
    try:
        payload: object = json.loads(raw)
    except ValueError as exc:
        msg = "university cookies are not JSON"
        raise RuntimeError(msg) from exc
    if not isinstance(payload, dict):
        msg = "university cookies are not an object"
        raise RuntimeError(msg)
    cookies: dict[str, str] = {}
    for key, value in payload.items():
        if isinstance(key, str) and isinstance(value, str):
            cookies[key] = value
    return cookies


def encode_cookies(cookies: dict[str, str]) -> str:
    return json.dumps(cookies, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def only_new(current: list[GradeItem], previous: list[GradeItem]) -> list[GradeItem]:
    known = {(item.subject, item.grade, item.awarded_on) for item in previous}
    return [item for item in current if (item.subject, item.grade, item.awarded_on) not in known]


def upcoming_deadlines(items: list[DeadlineItem], now: datetime) -> list[DeadlineItem]:
    return [item for item in items if item.due_at >= now]


def deadline_external_id(item: DeadlineItem) -> str:
    course = item.course.casefold() if item.course else ""
    return f"deadline:{course}:{item.title.casefold()}:{item.due_at.isoformat()}"


def deadline_drafts(items: list[DeadlineItem]) -> list[TaskDraft]:
    drafts: list[TaskDraft] = []
    for item in items:
        parts = [part for part in (item.course, item.detail) if part]
        metadata = {"kind": "deadline"}
        if item.course:
            metadata["course"] = item.course
        drafts.append(
            TaskDraft(
                external_id=deadline_external_id(item),
                title=item.title,
                description="\n".join(parts),
                deadline=item.due_at,
                metadata=metadata,
            )
        )
    return drafts


def drafts_to_insert(drafts: list[TaskDraft], existing_external_ids: set[str]) -> list[TaskDraft]:
    """Оставляет черновики, чьего ``external_id`` ещё нет. Повтор внутри пачки тоже схлопывается."""

    seen = set(existing_external_ids)
    fresh: list[TaskDraft] = []
    for draft in drafts:
        if draft.external_id in seen:
            continue
        seen.add(draft.external_id)
        fresh.append(draft)
    return fresh


class SqlTaskStore:
    """Читает и дописывает ``tasks``. Пара source и external_id второй раз не вставляется."""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def existing_external_ids(self) -> set[str]:
        async with self._factory() as session:
            result = await session.execute(
                select(TaskRow.external_id).where(TaskRow.source == UNIVERSITY_SOURCE)
            )
            return {value for value in result.scalars().all() if isinstance(value, str)}

    async def insert(self, drafts: list[TaskDraft]) -> None:
        if not drafts:
            return
        async with self._factory() as session:
            result = await session.execute(
                select(TaskRow.external_id).where(
                    TaskRow.source == UNIVERSITY_SOURCE,
                    TaskRow.external_id.in_([draft.external_id for draft in drafts]),
                )
            )
            found = {value for value in result.scalars().all() if isinstance(value, str)}
            now = datetime.now(UTC)
            for draft in drafts_to_insert(drafts, found):
                session.add(
                    TaskRow(
                        id=uuid4(),
                        source=UNIVERSITY_SOURCE,
                        external_id=draft.external_id,
                        title=draft.title,
                        description=draft.description,
                        status=NEW_TASK_STATUS,
                        priority=NEW_TASK_PRIORITY,
                        deadline=draft.deadline,
                        metadata_=draft.metadata,
                        created_at=now,
                    )
                )
            await session.commit()


async def sync_parsed_deadlines(
    tasks: TaskStore,
    items: list[DeadlineItem],
    now: datetime,
) -> list[TaskDraft]:
    drafts = deadline_drafts(upcoming_deadlines(items, now))
    if not drafts:
        return []
    fresh = drafts_to_insert(drafts, await tasks.existing_external_ids())
    if fresh:
        await tasks.insert(fresh)
    return fresh


async def poll_account(
    redis: RedisStore,
    settings: UniversitySettings,
    fetcher: PageFetcher,
    tasks: TaskStore,
    now: datetime | None = None,
) -> PollOutcome:
    """Один обход. При ``GAME_MODE=1`` сеть, кэш и таблица ``tasks`` не трогаются."""

    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return PollOutcome(game_mode=reading.value, deferred=True, fetched=False)
    if not settings.schedule_url and not settings.grades_url and not settings.deadlines_url:
        return PollOutcome(game_mode=reading.value, deferred=False, fetched=False)

    clock = now or datetime.now(UTC)
    if settings.login and settings.password:
        cookies = await fetcher.open_session(settings.login, settings.password)
    else:
        cookies = decode_cookies(await redis.get(COOKIE_KEY))

    async def fetch(url: str) -> str:
        nonlocal cookies
        html, cookies = await fetcher.get_text(url, cookies)
        if is_login_page(html) and settings.login and settings.password:
            cookies = await fetcher.open_session(settings.login, settings.password)
            html, cookies = await fetcher.get_text(url, cookies)
        return html

    schedule_body: str | None = None
    if settings.schedule_url:
        schedule_body = await fetch(schedule_request_url(settings.schedule_url, clock))
        await redis.set(SCHEDULE_CACHE_KEY, _dump(parse_schedule(schedule_body)))
    if settings.grades_url:
        html = await fetch(settings.grades_url)
        stored = await redis.get(GRADES_CACHE_KEY)
        await redis.set(GRADES_PREVIOUS_KEY, stored if stored is not None else "[]")
        await redis.set(GRADES_CACHE_KEY, _dump(parse_grades(html)))
    if settings.deadlines_url:
        if schedule_body is not None and uses_lesson_pages(settings.deadlines_url):
            parsed: list[DeadlineItem] = []
            for page in task_page_urls(schedule_body):
                parsed.extend(parse_deadlines(await fetch(page)))
        else:
            parsed = parse_deadlines(await fetch(settings.deadlines_url))
        await redis.set(DEADLINES_CACHE_KEY, _dump(parsed))
        await sync_parsed_deadlines(tasks, parsed, clock)
    await redis.set(COOKIE_KEY, encode_cookies(cookies))
    return PollOutcome(game_mode=reading.value, deferred=False, fetched=True)


async def collect_schedule(
    redis: RedisStore,
    settings: UniversitySettings,
    fetcher: PageFetcher,
    tasks: TaskStore,
) -> ScheduleSnapshot:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return ScheduleSnapshot(game_mode=reading.value, deferred=True, items=None)
    await poll_account(redis, settings, fetcher, tasks)
    items = load_schedule(await redis.get(SCHEDULE_CACHE_KEY))
    return ScheduleSnapshot(game_mode=reading.value, deferred=False, items=items)


async def collect_new_grades(
    redis: RedisStore,
    settings: UniversitySettings,
    fetcher: PageFetcher,
    tasks: TaskStore,
) -> NewGrades:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return NewGrades(game_mode=reading.value, deferred=True, grades=None)
    await poll_account(redis, settings, fetcher, tasks)
    current = load_grades(await redis.get(GRADES_CACHE_KEY))
    previous = load_grades(await redis.get(GRADES_PREVIOUS_KEY))
    return NewGrades(
        game_mode=reading.value,
        deferred=False,
        grades=only_new(current, previous),
    )


async def collect_upcoming_deadlines(
    redis: RedisStore,
    settings: UniversitySettings,
    fetcher: PageFetcher,
    tasks: TaskStore,
    now: datetime | None = None,
) -> UpcomingDeadlines:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return UpcomingDeadlines(game_mode=reading.value, deferred=True, deadlines=None)
    clock = now or datetime.now(UTC)
    await poll_account(redis, settings, fetcher, tasks, clock)
    items = load_deadlines(await redis.get(DEADLINES_CACHE_KEY))
    return UpcomingDeadlines(
        game_mode=reading.value,
        deferred=False,
        deadlines=upcoming_deadlines(items, clock),
    )


def register_poll(scheduler: AsyncIOScheduler, job: Callable[[], Awaitable[None]]) -> None:
    """Первый запуск — через интервал, не в момент старта процесса."""

    tz = scheduler.timezone
    first = datetime.now(tz) + timedelta(seconds=POLL_INTERVAL_SECONDS)
    scheduler.add_job(
        job,
        trigger="interval",
        seconds=POLL_INTERVAL_SECONDS,
        next_run_time=first,
        coalesce=True,
        max_instances=1,
        id=_POLL_JOB_ID,
        replace_existing=True,
    )


@asynccontextmanager
async def lifespan(_server: FastMCP[Any]) -> AsyncIterator[dict[str, Any]]:
    database_url = os.environ.get("DATABASE_URL", "")
    engine = open_engine(database_url)
    redis = AsyncRedisReader(open_redis(redis_url_from_env()))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = settings_from_env()
    fetcher = HttpxFetcher()
    tasks = SqlTaskStore(factory)
    scheduler = AsyncIOScheduler(timezone="UTC")

    async def poll_job() -> None:
        await poll_account(redis, settings, fetcher, tasks)

    register_poll(scheduler, poll_job)
    scheduler.start()
    try:
        yield {
            "runtime": Runtime(redis, factory, settings, fetcher, scheduler, tasks),
        }
    finally:
        scheduler.shutdown(wait=False)
        await redis.aclose()
        await engine.dispose()


mcp: FastMCP[Any] = FastMCP("mcp-university", lifespan=lifespan)


def _runtime(ctx: Context) -> Runtime:
    found: object = ctx.lifespan_context.get("runtime")
    if isinstance(found, Runtime):
        return found
    msg = "PostgreSQL и Redis не подключены"
    raise RuntimeError(msg)


@mcp.tool
async def get_schedule(ctx: Context) -> ScheduleSnapshot:
    """Расписание из кэша после обхода кабинета. При GAME_MODE=1 сайт не запрашивается."""

    runtime = _runtime(ctx)
    return await collect_schedule(runtime.redis, runtime.settings, runtime.fetcher, runtime.tasks)


@mcp.tool
async def get_new_grades(ctx: Context) -> NewGrades:
    """Оценки, которых не было в предыдущем снимке. При GAME_MODE=1 сайт не запрашивается."""

    runtime = _runtime(ctx)
    return await collect_new_grades(runtime.redis, runtime.settings, runtime.fetcher, runtime.tasks)


@mcp.tool
async def get_upcoming_deadlines(ctx: Context) -> UpcomingDeadlines:
    """Будущие дедлайны кабинета. Новые строки пишутся в tasks. При GAME_MODE=1 база молчит."""

    runtime = _runtime(ctx)
    return await collect_upcoming_deadlines(
        runtime.redis,
        runtime.settings,
        runtime.fetcher,
        runtime.tasks,
    )


if __name__ == "__main__":
    # Шаблон остаётся на stdio. Этот сервис в compose должен отвечать по SSE.
    mcp.run(transport="sse", host="0.0.0.0", port=8000)
