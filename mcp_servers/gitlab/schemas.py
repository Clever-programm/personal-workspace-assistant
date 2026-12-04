"""Контракты Pydantic v2 для mcp-gitlab.

Инструменты читают GitLab и не являются таблицами ERD. Своих таблиц сервер не вводит:
в ``ARCHITECTURE.md`` §4 для работы уже есть ``TASKS``, но спецификация не описывает,
какие поля Issue или пайплайна в неё писать, поэтому инструменты только возвращают ответ.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class GameModeReading(BaseModel):
    """Значение ключа Redis ``GAME_MODE``. Активен только при строке ``1``."""

    model_config = ConfigDict(extra="forbid")

    value: str | None
    active: bool


class AssignedIssue(BaseModel):
    """Назначенный пользователю Issue. ``state`` — состояние в GitLab, не статус ``TASKS``."""

    model_config = ConfigDict(extra="forbid")

    id: int
    iid: int
    project_id: int
    title: str
    state: str
    web_url: str


class OpenMergeRequest(BaseModel):
    """Открытый Merge Request и его статусы в GitLab."""

    model_config = ConfigDict(extra="forbid")

    id: int
    iid: int
    project_id: int
    title: str
    state: str
    merge_status: str | None
    source_branch: str
    target_branch: str
    web_url: str


class PipelineStatus(BaseModel):
    """Последний пайплайн проекта. Пустые поля — пайплайна в ответе GitLab не было."""

    model_config = ConfigDict(extra="forbid")

    project_id: int
    project_path: str
    pipeline_id: int | None
    status: str | None
    ref: str | None
    web_url: str | None


class CommitSummary(BaseModel):
    """Сводка push-события: сколько коммитов ушло и заголовок верхнего."""

    model_config = ConfigDict(extra="forbid")

    project_id: int | None
    ref: str | None
    title: str | None
    commit_count: int | None
    sha: str | None
    created_at: str | None


class IssueList(BaseModel):
    """``deferred`` — Game Mode, GitLab не вызывался. Тогда ``issues`` равно ``None``."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    issues: list[AssignedIssue] | None


class MergeRequestList(BaseModel):
    """``deferred`` — Game Mode, GitLab не вызывался. Тогда ``merge_requests`` равно ``None``."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    merge_requests: list[OpenMergeRequest] | None


class PipelineStatusList(BaseModel):
    """``deferred`` — Game Mode, GitLab не вызывался. Тогда ``pipelines`` равно ``None``."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    pipelines: list[PipelineStatus] | None


class CommitSummaryList(BaseModel):
    """``deferred`` — Game Mode, GitLab не вызывался. Тогда ``commits`` равно ``None``."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    commits: list[CommitSummary] | None
