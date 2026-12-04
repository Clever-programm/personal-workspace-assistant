"""mcp-browser-agent: черновик формы и отправка после подтверждения.

Образ копирует только ``server.py`` и ``schemas.py``, поэтому модуль не импортирует ``core/``.
Playwright здесь, не в ``core/``. Перед работой читается ``GAME_MODE``: при ``1``
браузер не открывается, mcp-vault не вызывается, ``tasks`` не пишется.

``fill_registration_form`` заполняет страницу, снимает скриншот, кладёт состояние
браузера в Redis и возвращает ``PENDING_CONFIRMATION``. Кнопку Submit на этом
шаге не нажимает. ``confirm_and_submit`` нажимает её и добавляет строку ``tasks``.

Отдельной таблицы подтверждения в ERD нет. ``tasks.status`` остаётся ``todo``:
значения ``PENDING_CONFIRMATION`` в комментарии колонки нет. Дедлайн и приоритет
спека для формы не задаёт: дедлайн — момент подтверждения, приоритет ``1``.
Ответ на открытый вопрос — найденные описания портфолио, не ответ LLM:
спека не называет модель для текста формы.

Профиль, поиск и резюме запрашиваются у mcp-vault по HTTP внутри сети compose.
Имя ``VAULT_BASE_URL`` спека не фиксирует.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import wraps
from typing import Any, Protocol
from uuid import UUID, uuid4

import httpx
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
    PENDING_CONFIRMATION,
    FillResult,
    FormField,
    GameModeReading,
    SessionState,
    SubmitResult,
)

logger = logging.getLogger("mcp.browser")

GAME_MODE_KEY = "GAME_MODE"
REDACTED = "***REDACTED***"
HACKATHON_SOURCE = "hackathon"
TASK_STATUS = "todo"
TASK_PRIORITY = 1
SESSION_PREFIX = "browser:session:"
_ASYNCPG_PREFIX = "postgresql+asyncpg://"
_DEFAULT_REDIS_URL = "redis://redis:6379/0"
_DEFAULT_VAULT_URL = "http://mcp-vault:8000"
_ANSWER_HITS = 3
_SKIP_TYPES = frozenset(
    {"hidden", "submit", "button", "password", "reset", "image", "checkbox", "radio", "file"}
)
_FILE_HINTS = ("resume", "cv", "резюме", "curriculum")
_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("email", ("e-mail", "email", "почта")),
    ("telegram_handle", ("telegram", "телеграм")),
    ("phone", ("телефон", "phone", "mobile")),
    ("birth_date", ("birth", "рожден")),
    ("github_url", ("github",)),
    ("t_shirt_size", ("t-shirt", "tshirt", "футбол")),
    ("faculty_and_group", ("faculty", "факультет", "групп")),
    ("university", ("university", "университет", "вуз")),
    ("skills_matrix", ("skills", "стек", "навык")),
    ("full_name", ("full_name", "fullname", "фио", "фамилия", "имя", "name")),
)
_ALWAYS_MASK = frozenset(
    {
        "full_name",
        "birth_date",
        "phone",
        "email",
        "telegram_handle",
        "github_url",
        "screenshot_base64",
        "content_base64",
        "plaintext_base64",
        "payload_base64",
    }
)
_MASK_PARTS = ("password", "secret", "token", "fernet", "payload")
_SUBMIT_NAME = re.compile(r"submit|отправить", re.IGNORECASE)


class RedisStore(Protocol):
    async def get(self, name: str) -> str | None: ...

    async def set(self, name: str, value: str) -> None: ...

    async def delete(self, name: str) -> None: ...


@dataclass(frozen=True)
class ProfileView:
    user_id: UUID
    full_name: str
    birth_date: str
    phone: str
    email: str
    telegram_handle: str
    github_url: str
    university: str
    faculty_and_group: str
    t_shirt_size: str
    skills_matrix: dict[str, Any]


@dataclass(frozen=True)
class PortfolioHit:
    project_name: str
    role: str
    description: str
    score: float


@dataclass(frozen=True)
class ResumeFile:
    filename: str
    content: bytes


@dataclass(frozen=True)
class ProfileLoad:
    deferred: bool
    ambiguous: bool
    profile: ProfileView | None


@dataclass(frozen=True)
class SearchLoad:
    deferred: bool
    hits: list[PortfolioHit]


@dataclass(frozen=True)
class ResumeLoad:
    deferred: bool
    resume: ResumeFile | None


class VaultClient(Protocol):
    async def load_profile(self) -> ProfileLoad: ...

    async def search(self, query: str) -> SearchLoad: ...

    async def resume(self) -> ResumeLoad: ...


@dataclass(frozen=True)
class PlannedFill:
    selector: str
    kind: str
    value: str
    filename: str
    content: bytes


class PageSession(Protocol):
    async def open(self, url: str) -> str: ...

    async def fields(self) -> list[FormField]: ...

    async def fill(self, selector: str, value: str) -> None: ...

    async def choose(self, selector: str, value: str) -> None: ...

    async def attach(self, selector: str, filename: str, content: bytes) -> None: ...

    async def screenshot(self) -> bytes: ...

    async def dump_state(self) -> dict[str, Any]: ...

    async def restore(self, url: str, state: dict[str, Any]) -> None: ...

    async def click_submit(self) -> None: ...

    async def close(self) -> None: ...


class PageFactory(Protocol):
    def open_session(self) -> PageSession: ...


@dataclass(frozen=True)
class TaskDraft:
    source: str
    external_id: str
    title: str
    description: str
    status: str
    priority: int
    deadline: datetime
    metadata: dict[str, str]


class TaskStore(Protocol):
    async def add(self, draft: TaskDraft) -> UUID: ...


class Runtime:
    def __init__(
        self,
        redis: RedisStore,
        vault: VaultClient,
        pages: PageFactory,
        tasks: TaskStore,
    ) -> None:
        self.redis = redis
        self.vault = vault
        self.pages = pages
        self.tasks = tasks


def game_mode_active(value: str | None) -> bool:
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


def vault_base_from_env() -> str:
    raw = os.environ.get("VAULT_BASE_URL", _DEFAULT_VAULT_URL).strip()
    return (raw or _DEFAULT_VAULT_URL).rstrip("/")


def open_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(require_database_url(database_url), pool_pre_ping=True)


def open_redis(url: str) -> Redis:
    return Redis.from_url(url, decode_responses=True)


class AsyncRedisStore:
    def __init__(self, client: Redis) -> None:
        self._client = client

    async def get(self, name: str) -> str | None:
        value: object = await self._client.get(name)
        if isinstance(value, str) or value is None:
            return value
        return None

    async def set(self, name: str, value: str) -> None:
        await self._client.set(name, value)

    async def delete(self, name: str) -> None:
        await self._client.delete(name)

    async def aclose(self) -> None:
        await self._client.aclose()


def _hidden_key(key: str) -> bool:
    if key in _ALWAYS_MASK:
        return True
    folded = key.casefold()
    return any(part in folded for part in _MASK_PARTS)


def mask_for_log(value: object) -> object:
    if hasattr(value, "model_dump"):
        dump = value.model_dump
        if callable(dump):
            return mask_for_log(dump(mode="json"))
    if isinstance(value, dict):
        masked: dict[str, object] = {}
        for key, item in value.items():
            key_text = str(key)
            if _hidden_key(key_text):
                masked[key_text] = REDACTED
            else:
                masked[key_text] = mask_for_log(item)
        return masked
    if isinstance(value, list | tuple):
        return [mask_for_log(item) for item in value]
    return value


def masks_sensitive_logs[T](
    fn: Callable[..., Awaitable[T]],
) -> Callable[..., Awaitable[T]]:
    """Маскирует скриншот и поля профиля, если инструмент попадает в журнал."""

    @wraps(fn)
    async def wrapped(*args: object, **kwargs: object) -> T:
        safe = {key: item for key, item in kwargs.items() if key != "ctx"}
        logger.info("tool %s args %s", fn.__name__, mask_for_log(safe))
        result = await fn(*args, **kwargs)
        logger.info("tool %s result %s", fn.__name__, mask_for_log(result))
        return result

    return wrapped


def require_url(url: str) -> str:
    text = url.strip()
    if not text.startswith(("http://", "https://")):
        msg = "url должен быть http(s)"
        raise RuntimeError(msg)
    return text


def require_session_id(raw: str) -> str:
    try:
        return str(UUID(raw))
    except ValueError as exc:
        msg = "session_id не UUID"
        raise RuntimeError(msg) from exc


def session_key(session_id: str) -> str:
    return f"{SESSION_PREFIX}{session_id}"


def _unsafe(value: str) -> bool:
    return any(char in value for char in '"\\\n\r')


def selector_for(field: FormField) -> str | None:
    if field.name and not _unsafe(field.name):
        return f'{field.tag}[name="{field.name}"]'
    if field.field_id and not _unsafe(field.field_id):
        return f'[id="{field.field_id}"]'
    return None


def haystack(field: FormField) -> str:
    return " ".join(
        (field.name, field.field_id, field.label, field.placeholder, field.input_type)
    ).casefold()


def match_key(field: FormField) -> str | None:
    if field.input_type in _SKIP_TYPES or field.tag == "select" and field.input_type == "file":
        return None
    text = haystack(field)
    if any(word in text for word in ("password", "csrf")):
        return None
    if field.input_type == "email":
        return "email"
    if field.input_type == "tel":
        return "phone"
    for key, hints in _RULES:
        if any(hint in text for hint in hints):
            if key == "full_name" and "user" in text and "full" not in text and "фио" not in text:
                return None
            return key
    return None


def is_open_text(field: FormField) -> bool:
    if field.input_type in _SKIP_TYPES:
        return False
    if match_key(field) is not None:
        return False
    text = haystack(field)
    if "login" in text or "username" in text or "user_name" in text:
        return False
    if field.tag == "textarea":
        return True
    return field.tag == "input" and field.input_type in {"", "text", "search"}


def profile_value(profile: ProfileView, key: str) -> str:
    if key == "skills_matrix":
        return json.dumps(profile.skills_matrix, ensure_ascii=False, sort_keys=True)
    value = getattr(profile, key, "")
    return value if isinstance(value, str) else ""


def option_match(value: str, options: list[str]) -> str | None:
    folded = value.casefold()
    for option in options:
        if option.casefold() == folded:
            return option
    return None


def answer_from(hits: list[PortfolioHit]) -> str:
    ordered = sorted(hits, key=lambda hit: hit.score, reverse=True)
    lines = [
        f"{hit.project_name} ({hit.role}): {hit.description}"
        for hit in ordered[:_ANSWER_HITS]
        if hit.description
    ]
    return "\n".join(lines)


def search_query(extra: str, fields: list[FormField]) -> str:
    labels: list[str] = []
    for field in fields:
        if not is_open_text(field):
            continue
        label = field.label or field.placeholder or field.name
        if label:
            labels.append(label)
    parts = [extra.strip(), *labels]
    return "\n".join(part for part in parts if part)


def required_resume_fields(fields: list[FormField]) -> list[FormField]:
    files = [field for field in fields if field.input_type == "file"]
    required = [field for field in files if field.required]
    if len(required) == 1:
        return required
    return [field for field in required if any(hint in haystack(field) for hint in _FILE_HINTS)]


def plan_fills(
    fields: list[FormField],
    profile: ProfileView,
    hits: list[PortfolioHit],
    resume: ResumeFile | None,
) -> tuple[list[PlannedFill], bool]:
    """Какие поля заполнить. Submit сюда не входит."""

    planned: list[PlannedFill] = []
    answer = answer_from(hits)
    for field in fields:
        if field.input_type in _SKIP_TYPES and field.input_type != "file":
            continue
        selector = selector_for(field)
        if selector is None or field.input_type == "file":
            continue
        key = match_key(field)
        if key is not None:
            value = profile_value(profile, key)
            if not value:
                continue
            if field.tag == "select":
                if field.options:
                    chosen = option_match(value, field.options)
                    if chosen is None:
                        continue
                    value = chosen
                planned.append(PlannedFill(selector, "select", value, "", b""))
            else:
                planned.append(PlannedFill(selector, "text", value, "", b""))
            continue
        if is_open_text(field) and answer:
            planned.append(PlannedFill(selector, "text", answer, "", b""))
    targets = required_resume_fields(fields)
    missing = bool(targets) and resume is None
    if resume is not None:
        for field in targets:
            selector = selector_for(field)
            if selector is None:
                missing = True
                continue
            planned.append(PlannedFill(selector, "file", "", resume.filename, resume.content))
    return planned, missing


def _text_field(data: dict[str, object], key: str) -> str:
    value = data.get(key)
    if isinstance(value, str):
        return value
    msg = f"vault profile без {key}"
    raise RuntimeError(msg)


def _uuid_field(data: dict[str, object], key: str) -> UUID:
    raw = _text_field(data, key)
    try:
        return UUID(raw)
    except ValueError as exc:
        msg = f"vault profile без {key}"
        raise RuntimeError(msg) from exc


def parse_profile(body: object) -> ProfileView:
    if not isinstance(body, dict):
        msg = "vault profile не объект"
        raise RuntimeError(msg)
    skills = body.get("skills_matrix")
    if not isinstance(skills, dict):
        msg = "vault profile без skills_matrix"
        raise RuntimeError(msg)
    return ProfileView(
        user_id=_uuid_field(body, "user_id"),
        full_name=_text_field(body, "full_name"),
        birth_date=_text_field(body, "birth_date"),
        phone=_text_field(body, "phone"),
        email=_text_field(body, "email"),
        telegram_handle=_text_field(body, "telegram_handle"),
        github_url=_text_field(body, "github_url"),
        university=_text_field(body, "university"),
        faculty_and_group=_text_field(body, "faculty_and_group"),
        t_shirt_size=_text_field(body, "t_shirt_size"),
        skills_matrix={str(key): item for key, item in skills.items()},
    )


def _score(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    return float(value)


def parse_hits(body: object) -> list[PortfolioHit]:
    if not isinstance(body, dict):
        msg = "vault search не объект"
        raise RuntimeError(msg)
    raw = body.get("hits")
    if raw is None:
        return []
    if not isinstance(raw, list):
        msg = "vault search не список"
        raise RuntimeError(msg)
    hits: list[PortfolioHit] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = item.get("project_name")
        role = item.get("role")
        description = item.get("description")
        hits.append(
            PortfolioHit(
                project_name=name if isinstance(name, str) else "",
                role=role if isinstance(role, str) else "",
                description=description if isinstance(description, str) else "",
                score=_score(item.get("score")),
            )
        )
    return hits


def _deferred_flag(body: object) -> bool:
    return isinstance(body, dict) and body.get("deferred") is True


class HttpxVault:
    """HTTP к mcp-vault. Тело ответа в журнал не пишется."""

    def __init__(self, base_url: str) -> None:
        self._base = base_url.rstrip("/")

    async def _request(
        self, method: str, path: str, payload: dict[str, str] | None
    ) -> httpx.Response:
        try:
            async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
                if method == "GET":
                    return await client.get(f"{self._base}{path}")
                return await client.post(f"{self._base}{path}", json=payload)
        except httpx.HTTPError as exc:
            msg = "vault недоступен"
            raise RuntimeError(msg) from exc

    def _json(self, response: httpx.Response) -> object:
        try:
            body: object = response.json()
        except ValueError as exc:
            msg = f"vault ответил {response.status_code}"
            raise RuntimeError(msg) from exc
        return body

    async def load_profile(self) -> ProfileLoad:
        response = await self._request("GET", "/internal/profile", None)
        if response.status_code == 409:
            return ProfileLoad(deferred=False, ambiguous=True, profile=None)
        if response.status_code == 404:
            return ProfileLoad(deferred=False, ambiguous=False, profile=None)
        body = self._json(response)
        if response.status_code >= 400:
            msg = f"vault ответил {response.status_code}"
            raise RuntimeError(msg)
        if _deferred_flag(body):
            return ProfileLoad(deferred=True, ambiguous=False, profile=None)
        if not isinstance(body, dict):
            msg = "vault profile не объект"
            raise RuntimeError(msg)
        return ProfileLoad(
            deferred=False, ambiguous=False, profile=parse_profile(body.get("profile"))
        )

    async def search(self, query: str) -> SearchLoad:
        response = await self._request("POST", "/internal/portfolio/search", {"query": query})
        body = self._json(response)
        if response.status_code >= 400:
            msg = f"vault ответил {response.status_code}"
            raise RuntimeError(msg)
        if _deferred_flag(body):
            return SearchLoad(deferred=True, hits=[])
        return SearchLoad(deferred=False, hits=parse_hits(body))

    async def resume(self) -> ResumeLoad:
        response = await self._request("GET", "/internal/resume", None)
        if response.status_code == 404:
            return ResumeLoad(deferred=False, resume=None)
        body = self._json(response)
        if response.status_code >= 400:
            msg = f"vault ответил {response.status_code}"
            raise RuntimeError(msg)
        if _deferred_flag(body):
            return ResumeLoad(deferred=True, resume=None)
        if not isinstance(body, dict):
            msg = "vault resume не объект"
            raise RuntimeError(msg)
        filename = body.get("filename")
        encoded = body.get("content_base64")
        if not isinstance(filename, str) or not isinstance(encoded, str):
            return ResumeLoad(deferred=False, resume=None)
        try:
            content = base64.b64decode(encoded, validate=True)
        except ValueError as exc:
            msg = "vault resume не base64"
            raise RuntimeError(msg) from exc
        return ResumeLoad(deferred=False, resume=ResumeFile(filename=filename, content=content))


def _field_from_object(item: object) -> FormField | None:
    if not isinstance(item, dict):
        return None
    tag = item.get("tag")
    if not isinstance(tag, str) or not tag:
        return None
    options_raw = item.get("options")
    options = (
        [option for option in options_raw if isinstance(option, str)]
        if isinstance(options_raw, list)
        else []
    )

    def text(key: str) -> str:
        value = item.get(key)
        return value if isinstance(value, str) else ""

    return FormField(
        name=text("name"),
        field_id=text("field_id"),
        tag=tag,
        input_type=text("input_type"),
        label=text("label"),
        placeholder=text("placeholder"),
        required=item.get("required") is True,
        options=options,
    )


class PlaywrightPage:
    """Chromium. Импорт Playwright внутри методов, чтобы тесты его не грузили."""

    def __init__(self) -> None:
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None

    async def open(self, url: str) -> str:
        from playwright.async_api import async_playwright

        manager = async_playwright()
        self._playwright = await manager.start()
        self._browser = await self._playwright.chromium.launch(headless=True)
        self._context = await self._browser.new_context()
        self._page = await self._context.new_page()
        await self._page.goto(url)
        title: object = await self._page.title()
        return title if isinstance(title, str) else ""

    async def fields(self) -> list[FormField]:
        if self._page is None:
            msg = "Страница не открыта"
            raise RuntimeError(msg)
        raw: object = await self._page.evaluate(_FIELD_SCRIPT)
        found: list[FormField] = []
        if isinstance(raw, list):
            for item in raw:
                field = _field_from_object(item)
                if field is not None:
                    found.append(field)
        return found

    async def fill(self, selector: str, value: str) -> None:
        if self._page is None:
            msg = "Страница не открыта"
            raise RuntimeError(msg)
        await self._page.locator(selector).fill(value)

    async def choose(self, selector: str, value: str) -> None:
        if self._page is None:
            msg = "Страница не открыта"
            raise RuntimeError(msg)
        await self._page.locator(selector).select_option(value)

    async def attach(self, selector: str, filename: str, content: bytes) -> None:
        if self._page is None:
            msg = "Страница не открыта"
            raise RuntimeError(msg)
        await self._page.locator(selector).set_input_files(
            {"name": filename, "mimeType": "application/pdf", "buffer": content}
        )

    async def screenshot(self) -> bytes:
        if self._page is None:
            msg = "Страница не открыта"
            raise RuntimeError(msg)
        shot: object = await self._page.screenshot(full_page=True)
        if isinstance(shot, bytes):
            return shot
        msg = "Скриншот не bytes"
        raise RuntimeError(msg)

    async def dump_state(self) -> dict[str, Any]:
        if self._context is None:
            msg = "Страница не открыта"
            raise RuntimeError(msg)
        state: object = await self._context.storage_state()
        if isinstance(state, dict):
            return {str(key): item for key, item in state.items()}
        msg = "Сессия браузера не объект"
        raise RuntimeError(msg)

    async def restore(self, url: str, state: dict[str, Any]) -> None:
        from playwright.async_api import async_playwright

        if self._playwright is None:
            manager = async_playwright()
            self._playwright = await manager.start()
            self._browser = await self._playwright.chromium.launch(headless=True)
        self._context = await self._browser.new_context(storage_state=state)
        self._page = await self._context.new_page()
        await self._page.goto(url)

    async def click_submit(self) -> None:
        if self._page is None:
            msg = "Страница не открыта"
            raise RuntimeError(msg)
        locator: Any = self._page.locator('button[type="submit"], input[type="submit"]')
        count: object = await locator.count()
        if not isinstance(count, int) or count == 0:
            locator = self._page.get_by_role("button", name=_SUBMIT_NAME)
            count = await locator.count()
        if not isinstance(count, int) or count == 0:
            msg = "Кнопка отправки не найдена"
            raise RuntimeError(msg)
        await locator.first.click()

    async def close(self) -> None:
        browser: Any = self._browser
        playwright: Any = self._playwright
        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None
        if browser is not None:
            await browser.close()
        if playwright is not None:
            await playwright.stop()


_FIELD_SCRIPT = """() => {
  const out = [];
  for (const el of document.querySelectorAll("input, textarea, select")) {
    const id = el.id || "";
    let label = "";
    if (id && window.CSS) {
      const lab = document.querySelector(`label[for="${CSS.escape(id)}"]`);
      if (lab) label = lab.innerText || "";
    }
    if (!label && el.closest) {
      const parent = el.closest("label");
      if (parent) label = parent.innerText || "";
    }
    const options = [];
    if (el.tagName === "SELECT") {
      for (const option of el.options) options.push(option.value || option.text || "");
    }
    out.push({
      name: el.getAttribute("name") || "",
      field_id: id,
      tag: el.tagName.toLowerCase(),
      input_type: (el.getAttribute("type") || "").toLowerCase(),
      label,
      placeholder: el.getAttribute("placeholder") || "",
      required: Boolean(el.required),
      options,
    });
  }
  return out;
}"""


class PlaywrightFactory:
    def open_session(self) -> PageSession:
        return PlaywrightPage()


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


class SqlTasks:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def add(self, draft: TaskDraft) -> UUID:
        async with self._factory() as session:
            found = await session.execute(
                select(TaskRow.id).where(
                    TaskRow.source == draft.source,
                    TaskRow.external_id == draft.external_id,
                )
            )
            existing = found.scalar_one_or_none()
            if isinstance(existing, UUID):
                return existing
            item_id = uuid4()
            session.add(
                TaskRow(
                    id=item_id,
                    source=draft.source,
                    external_id=draft.external_id,
                    title=draft.title,
                    description=draft.description,
                    status=draft.status,
                    priority=draft.priority,
                    deadline=draft.deadline,
                    metadata_=draft.metadata,
                    created_at=datetime.now(UTC),
                )
            )
            await session.commit()
            return item_id


def _deferred_fill(reading: GameModeReading) -> FillResult:
    return FillResult(
        game_mode=reading.value,
        deferred=True,
        status=None,
        session_id=None,
        screenshot_base64=None,
        filled=None,
        resume_attached=None,
        detail=None,
    )


def _stopped_fill(reading: GameModeReading, detail: str) -> FillResult:
    return FillResult(
        game_mode=reading.value,
        deferred=False,
        status=None,
        session_id=None,
        screenshot_base64=None,
        filled=0,
        resume_attached=False,
        detail=detail,
    )


def task_draft(state: SessionState, session_id: str, now: datetime) -> TaskDraft:
    title = state.title.strip() or state.url
    description = state.extra_instructions.strip() or state.url
    return TaskDraft(
        source=HACKATHON_SOURCE,
        external_id=session_id,
        title=title,
        description=description,
        status=TASK_STATUS,
        priority=TASK_PRIORITY,
        deadline=now,
        metadata={
            "kind": "registration_form",
            "url": state.url,
            "session_id": session_id,
        },
    )


async def fill_registration(
    redis: RedisStore,
    vault: VaultClient,
    pages: PageFactory,
    url: str,
    extra_instructions: str,
    now: datetime,
) -> FillResult:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return _deferred_fill(reading)
    target = require_url(url)
    page = pages.open_session()
    try:
        title = await page.open(target)
        fields = await page.fields()
        profile_load = await vault.load_profile()
        if profile_load.deferred:
            return _deferred_fill(reading)
        if profile_load.ambiguous:
            return _stopped_fill(reading, "профилей больше одного")
        if profile_load.profile is None:
            return _stopped_fill(reading, "профиль не найден")
        query = search_query(extra_instructions, fields)
        found = await vault.search(query)
        if found.deferred:
            return _deferred_fill(reading)
        resume_load = await vault.resume()
        if resume_load.deferred:
            return _deferred_fill(reading)
        planned, missing = plan_fills(fields, profile_load.profile, found.hits, resume_load.resume)
        for action in planned:
            if action.kind == "file":
                await page.attach(action.selector, action.filename, action.content)
            elif action.kind == "select":
                await page.choose(action.selector, action.value)
            else:
                await page.fill(action.selector, action.value)
        shot = await page.screenshot()
        state = SessionState(
            url=target,
            title=title,
            extra_instructions=extra_instructions,
            storage_state=await page.dump_state(),
            created_at=now,
        )
        session_id = str(uuid4())
        await redis.set(session_key(session_id), state.model_dump_json())
        detail = "резюме не найдено" if missing else None
        attached = any(action.kind == "file" for action in planned)
        return FillResult(
            game_mode=reading.value,
            deferred=False,
            status=PENDING_CONFIRMATION,
            session_id=session_id,
            screenshot_base64=base64.b64encode(shot).decode("ascii"),
            filled=len(planned),
            resume_attached=attached,
            detail=detail,
        )
    finally:
        await page.close()


async def submit_saved_session(
    redis: RedisStore,
    pages: PageFactory,
    tasks: TaskStore,
    session_id: str,
    now: datetime,
) -> SubmitResult:
    reading = read_game_mode(await redis.get(GAME_MODE_KEY))
    if reading.active:
        return SubmitResult(
            game_mode=reading.value,
            deferred=True,
            submitted=None,
            task_id=None,
            detail=None,
        )
    key = session_key(require_session_id(session_id))
    raw = await redis.get(key)
    if raw is None:
        return SubmitResult(
            game_mode=reading.value,
            deferred=False,
            submitted=False,
            task_id=None,
            detail="сессия не найдена",
        )
    state = SessionState.model_validate_json(raw)
    page = pages.open_session()
    try:
        await page.restore(state.url, state.storage_state)
        await page.click_submit()
        item_id = await tasks.add(task_draft(state, require_session_id(session_id), now))
        await redis.delete(key)
        return SubmitResult(
            game_mode=reading.value,
            deferred=False,
            submitted=True,
            task_id=item_id,
            detail=None,
        )
    finally:
        await page.close()


@asynccontextmanager
async def lifespan(_server: FastMCP[Any]) -> AsyncIterator[dict[str, Any]]:
    database_url = os.environ.get("DATABASE_URL", "")
    engine = open_engine(database_url)
    redis = AsyncRedisStore(open_redis(redis_url_from_env()))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    runtime = Runtime(
        redis, HttpxVault(vault_base_from_env()), PlaywrightFactory(), SqlTasks(factory)
    )
    try:
        yield {"runtime": runtime}
    finally:
        await redis.aclose()
        await engine.dispose()


mcp: FastMCP[Any] = FastMCP("mcp-browser-agent", lifespan=lifespan)


def _runtime(ctx: Context) -> Runtime:
    found: object = ctx.lifespan_context.get("runtime")
    if isinstance(found, Runtime):
        return found
    msg = "PostgreSQL и Redis не подключены"
    raise RuntimeError(msg)


@mcp.tool
@masks_sensitive_logs
async def fill_registration_form(
    ctx: Context,
    url: str,
    extra_instructions: str,
) -> FillResult:
    """Открывает форму, заполняет её и возвращает скриншот. Submit не нажимает."""

    runtime = _runtime(ctx)
    return await fill_registration(
        runtime.redis,
        runtime.vault,
        runtime.pages,
        url,
        extra_instructions,
        datetime.now(UTC),
    )


@mcp.tool
@masks_sensitive_logs
async def confirm_and_submit(ctx: Context, session_id: str) -> SubmitResult:
    """Нажимает Submit только для сохранённой сессии и пишет событие в ``tasks``."""

    runtime = _runtime(ctx)
    return await submit_saved_session(
        runtime.redis,
        runtime.pages,
        runtime.tasks,
        session_id,
        datetime.now(UTC),
    )


if __name__ == "__main__":
    mcp.run(transport="sse", host="0.0.0.0", port=8000)
