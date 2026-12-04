"""Контракты Pydantic v2 для mcp-university.

Инструменты: ``get_schedule``, ``get_new_grades``, ``get_upcoming_deadlines``.
Расписание и оценки в ERD не описаны и остаются в Redis.
Дедлайны дополнительно пишутся в уже существующую таблицу ``tasks`` —
отдельной таблицы под них нет. Скачивание методичек по-прежнему без инструмента:
SPEC.md и AGENTS.md не называют его.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class GameModeReading(BaseModel):
    """Значение ключа Redis ``GAME_MODE``. Активен только при строке ``1``."""

    model_config = ConfigDict(extra="forbid")

    value: str | None
    active: bool


class ScheduleItem(BaseModel):
    """Занятие из календаря кабинета: название, интервал, аудитория и преподаватель."""

    model_config = ConfigDict(extra="forbid")

    subject: str
    when: str | None
    room: str | None
    teacher: str | None


class GradeItem(BaseModel):
    """Оценка со страницы успеваемости. ``awarded_on`` — учебный год, семестр и тип контроля."""

    model_config = ConfigDict(extra="forbid")

    subject: str
    grade: str
    awarded_on: str | None


class ScheduleSnapshot(BaseModel):
    """``deferred`` — Game Mode, кабинет не запрашивался и кэш не читался.

    ``items is None`` отличает паузу от пустого расписания.
    """

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    items: list[ScheduleItem] | None


class NewGrades(BaseModel):
    """Оценки, которых не было в предыдущем снимке.

    При ``deferred`` поле ``grades`` равно ``None``: снимок не читался и не обновлялся.
    """

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    grades: list[GradeItem] | None


class DeadlineItem(BaseModel):
    """Строка дедлайна. ``due_at`` — момент, который ляжет в колонку ``tasks.deadline``."""

    model_config = ConfigDict(extra="forbid")

    title: str
    due_at: datetime
    course: str | None
    detail: str | None


class UpcomingDeadlines(BaseModel):
    """Будущие дедлайны. При ``deferred`` список ``None``: сайт и ``tasks`` не трогались."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    deadlines: list[DeadlineItem] | None
