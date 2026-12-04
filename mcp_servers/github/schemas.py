"""Контракты Pydantic v2 для mcp-github.

Инструменты читают GitHub и не являются таблицами ERD. Своих таблиц сервер не вводит:
спецификация не описывает, какие поля Issue или проверки писать в ``TASKS``,
поэтому инструменты только возвращают ответ.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class GameModeReading(BaseModel):
    """Значение ключа Redis ``GAME_MODE``. Активен только при строке ``1``."""

    model_config = ConfigDict(extra="forbid")

    value: str | None
    active: bool


class AssignedIssue(BaseModel):
    """Открытый Issue, назначенный владельцу токена. Pull Request сюда не входит."""

    model_config = ConfigDict(extra="forbid")

    id: int
    number: int
    repository: str
    title: str
    state: str
    html_url: str


class OpenPullRequest(BaseModel):
    """Открытый Pull Request владельца токена и состояние слияния."""

    model_config = ConfigDict(extra="forbid")

    id: int
    number: int
    repository: str
    title: str
    state: str
    mergeable_state: str | None
    source_branch: str
    target_branch: str
    html_url: str


class CheckStatus(BaseModel):
    """Сводка Check Runs на последнем коммите ветки по умолчанию.

    Пустые ``sha`` и ``status`` — коммитов или проверок в ответе не было.
    """

    model_config = ConfigDict(extra="forbid")

    repository: str
    sha: str | None
    status: str | None
    conclusion: str | None
    check_count: int
    html_url: str | None


class CommitSummary(BaseModel):
    """Сводка push-события: сколько коммитов ушло и первая строка верхнего."""

    model_config = ConfigDict(extra="forbid")

    repository: str | None
    ref: str | None
    title: str | None
    commit_count: int | None
    sha: str | None
    created_at: str | None


class IssueList(BaseModel):
    """``deferred`` — Game Mode, GitHub не вызывался. Тогда ``issues`` равно ``None``."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    issues: list[AssignedIssue] | None


class PullRequestList(BaseModel):
    """``deferred`` — Game Mode, GitHub не вызывался. Тогда ``pull_requests`` равно ``None``."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    pull_requests: list[OpenPullRequest] | None


class CheckStatusList(BaseModel):
    """``deferred`` — Game Mode, GitHub не вызывался. Тогда ``checks`` равно ``None``."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    checks: list[CheckStatus] | None


class CommitSummaryList(BaseModel):
    """``deferred`` — Game Mode, GitHub не вызывался. Тогда ``commits`` равно ``None``."""

    model_config = ConfigDict(extra="forbid")

    game_mode: str | None
    deferred: bool
    commits: list[CommitSummary] | None
