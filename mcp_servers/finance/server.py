"""mcp-finance: пуши банка, выписки CSV/PDF и конверты.

Образ копирует только ``server.py`` и ``schemas.py``, поэтому модуль не импортирует ``core/``.
Колонки повторяют ``core/db/models.py``. Своих таблиц нет. Перед записью читается ``GAME_MODE``:
при ``1`` PostgreSQL не открывается.

Дедуп — точное совпадение суммы, ``transacted_at`` и магазина. У этих колонок в ERD нет
уникального ключа, поэтому проверка стоит в той же транзакции, что и вставка.
Расход уменьшает ``finance_accounts.balance`` и увеличивает ``envelopes.current_spent``.
Пороги: 80% и 100% от ``monthly_limit``. CSV пишется с source ``pdf_statement``:
отдельного значения для CSV в комментарии колонки нет.
"""

from __future__ import annotations

import base64
import binascii
import io
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from uuid import UUID, uuid4

import pandas as pd
import pdfplumber
from fastmcp import FastMCP
from fastmcp.server.context import Context
from redis.asyncio import Redis
from sqlalchemy import Date, DateTime, Numeric, String, select
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from schemas import GameModeReading, IngestResult, StatementResult

GAME_MODE_KEY = "GAME_MODE"
_ASYNCPG_PREFIX = "postgresql+asyncpg://"
_DEFAULT_REDIS_URL = "redis://redis:6379/0"
_PUSH_SOURCE = "android_push"
_STATEMENT_SOURCE = "pdf_statement"
_PUSH_FIELDS = frozenset(
    {"account_id", "envelope_id", "amount", "merchant", "transacted_at", "type"}
)
_AMOUNT_HEADERS = frozenset({"amount", "сумма"})
_MERCHANT_HEADERS = frozenset({"merchant", "магазин"})
_WHEN_HEADERS = frozenset({"transacted_at", "date", "дата"})
_TYPE_HEADERS = frozenset({"type", "тип"})
DedupKey = tuple[Decimal, datetime, str]


class RedisReader(Protocol):
    """Минимум клиента Redis с ``decode_responses``: чтение одного ключа."""

    async def get(self, name: str) -> str | None: ...


@dataclass(frozen=True)
class AccountView:
    """Снимок ``finance_accounts`` для расчёта, без лишних колонок."""

    id: UUID
    balance: Decimal


@dataclass(frozen=True)
class EnvelopeView:
    """Снимок ``envelopes``."""

    id: UUID
    category_name: str
    monthly_limit: Decimal
    current_spent: Decimal


@dataclass(frozen=True)
class LineDraft:
    """Одна операция до записи. Магазин уже без краевых пробелов."""

    amount: Decimal
    merchant: str
    transacted_at: datetime
    kind: str
    source: str


@dataclass(frozen=True)
class PlannedLine:
    draft: LineDraft
    transaction_id: UUID


@dataclass(frozen=True)
class Plan:
    """Что записать. Пустой ``inserted`` значит, что баланс и конверт не меняются."""

    inserted: tuple[PlannedLine, ...]
    duplicates: int
    balance: Decimal
    spent: Decimal
    warnings: tuple[str, ...]


class Ledger(Protocol):
    """Чтение и одна транзакция записи. Реализация на PostgreSQL ниже."""

    async def load(
        self,
        account_id: UUID,
        envelope_id: UUID,
    ) -> tuple[AccountView, EnvelopeView, set[DedupKey]]: ...

    async def apply(
        self,
        account_id: UUID,
        envelope_id: UUID,
        plan: Plan,
        now: datetime,
    ) -> None: ...


class Runtime:
    """Клиенты, которые lifespan отдаёт инструменту и внутреннему вебхуку."""

    def __init__(self, redis: RedisReader, ledger: Ledger) -> None:
        self.redis = redis
        self.ledger = ledger


class _RuntimeBox:
    def __init__(self) -> None:
        self.runtime: Runtime | None = None


_runtime_box = _RuntimeBox()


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


def warning_levels(spent: Decimal, limit: Decimal) -> tuple[str, ...]:
    """``80``, если расход достиг 80% лимита, и ``100``, если достиг лимита."""

    eighty = (limit * Decimal(80)) / Decimal(100)
    levels: list[str] = []
    if spent >= eighty:
        levels.append("80")
    if spent >= limit:
        levels.append("100")
    return tuple(levels)


def dedup_key(amount: Decimal, when: datetime, merchant: str) -> DedupKey:
    return (amount, when, merchant.strip())


def plan_lines(
    *,
    balance: Decimal,
    spent: Decimal,
    limit: Decimal,
    existing: set[DedupKey],
    drafts: list[LineDraft],
    new_id: Callable[[], UUID] = uuid4,
) -> Plan:
    """Считает новые строки. Повтор суммы, времени и магазина баланс не двигает."""

    seen = set(existing)
    inserted: list[PlannedLine] = []
    duplicates = 0
    new_balance = balance
    new_spent = spent
    expense_written = False
    for draft in drafts:
        key = dedup_key(draft.amount, draft.transacted_at, draft.merchant)
        if key in seen:
            duplicates += 1
            continue
        if draft.kind == "expense":
            new_balance -= draft.amount
            new_spent += draft.amount
            expense_written = True
        elif draft.kind == "income":
            new_balance += draft.amount
        else:
            msg = "Тип операции должен быть expense или income"
            raise RuntimeError(msg)
        seen.add(key)
        inserted.append(PlannedLine(draft=draft, transaction_id=new_id()))
    levels = warning_levels(new_spent, limit) if expense_written else ()
    return Plan(
        inserted=tuple(inserted),
        duplicates=duplicates,
        balance=new_balance,
        spent=new_spent,
        warnings=levels,
    )


def _parse_uuid(value: object, what: str) -> UUID:
    if not isinstance(value, str):
        msg = f"{what} должен быть строкой UUID"
        raise RuntimeError(msg)
    try:
        return UUID(value)
    except ValueError as exc:
        msg = f"{what} должен быть строкой UUID"
        raise RuntimeError(msg) from exc


def parse_amount(value: object) -> Decimal:
    """Строка или целое. Дробный JSON-number не берём: это двоичный float."""

    if isinstance(value, bool) or isinstance(value, float):
        msg = "Сумма должна быть строкой или целым"
        raise RuntimeError(msg)
    if isinstance(value, int):
        amount = Decimal(value)
    elif isinstance(value, str):
        try:
            amount = Decimal(value.strip())
        except InvalidOperation as exc:
            msg = "Сумма не является числом"
            raise RuntimeError(msg) from exc
    else:
        msg = "Сумма должна быть строкой или целым"
        raise RuntimeError(msg)
    if amount <= 0:
        msg = "Сумма должна быть положительной"
        raise RuntimeError(msg)
    return amount


def parse_when(value: object) -> datetime:
    if not isinstance(value, str):
        msg = "Время операции должно быть строкой ISO-8601"
        raise RuntimeError(msg)
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        msg = "Время операции должно быть строкой ISO-8601"
        raise RuntimeError(msg) from exc
    if parsed.tzinfo is None:
        msg = "Время операции должно содержать часовой пояс"
        raise RuntimeError(msg)
    return parsed


def parse_kind(value: object) -> str:
    if value is None:
        return "expense"
    if not isinstance(value, str):
        msg = "Тип операции должен быть expense или income"
        raise RuntimeError(msg)
    kind = value.strip().casefold()
    if not kind:
        return "expense"
    if kind not in {"expense", "income"}:
        msg = "Тип операции должен быть expense или income"
        raise RuntimeError(msg)
    return kind


def parse_push(body: object, source: str) -> tuple[UUID, UUID, LineDraft]:
    if not isinstance(body, dict):
        msg = "Пуш должен быть объектом"
        raise RuntimeError(msg)
    unknown = [key for key in body if not isinstance(key, str) or key not in _PUSH_FIELDS]
    if unknown:
        msg = "У пуша неизвестные поля"
        raise RuntimeError(msg)
    merchant = body.get("merchant")
    if not isinstance(merchant, str) or not merchant.strip():
        msg = "Магазин должен быть непустой строкой"
        raise RuntimeError(msg)
    draft = LineDraft(
        amount=parse_amount(body.get("amount")),
        merchant=merchant.strip(),
        transacted_at=parse_when(body.get("transacted_at")),
        kind=parse_kind(body.get("type")),
        source=source,
    )
    return (
        _parse_uuid(body.get("account_id"), "account_id"),
        _parse_uuid(body.get("envelope_id"), "envelope_id"),
        draft,
    )


def _header_map(headers: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for header in headers:
        key = header.strip().casefold()
        canonical = ""
        if key in _AMOUNT_HEADERS:
            canonical = "amount"
        elif key in _MERCHANT_HEADERS:
            canonical = "merchant"
        elif key in _WHEN_HEADERS:
            canonical = "transacted_at"
        elif key in _TYPE_HEADERS:
            canonical = "type"
        if not canonical:
            continue
        if canonical in found:
            msg = "В выписке повторяется колонка"
            raise RuntimeError(msg)
        found[canonical] = header
    for required in ("amount", "merchant", "transacted_at"):
        if required not in found:
            msg = "В выписке нет обязательной колонки"
            raise RuntimeError(msg)
    return found


def lines_from_records(records: list[dict[str, str]], source: str) -> list[LineDraft]:
    if not records:
        msg = "Выписка пуста"
        raise RuntimeError(msg)
    headers = list(records[0])
    mapping = _header_map(headers)
    drafts: list[LineDraft] = []
    for record in records:
        kind_header = mapping.get("type")
        kind = parse_kind(record.get(kind_header) if kind_header else None)
        merchant = record.get(mapping["merchant"], "")
        if not merchant.strip():
            msg = "Магазин должен быть непустой строкой"
            raise RuntimeError(msg)
        drafts.append(
            LineDraft(
                amount=parse_amount(record.get(mapping["amount"], "")),
                merchant=merchant.strip(),
                transacted_at=parse_when(record.get(mapping["transacted_at"], "")),
                kind=kind,
                source=source,
            )
        )
    return drafts


def _records_from_frame(frame: Any) -> list[dict[str, str]]:
    exported: object = frame.to_dict(orient="records")
    if not isinstance(exported, list):
        msg = "CSV не разобран"
        raise RuntimeError(msg)
    records: list[dict[str, str]] = []
    for item in exported:
        if not isinstance(item, dict):
            msg = "CSV не разобран"
            raise RuntimeError(msg)
        row: dict[str, str] = {}
        for key, value in item.items():
            if not isinstance(key, str):
                msg = "CSV не разобран"
                raise RuntimeError(msg)
            if isinstance(value, str):
                row[key] = value
            elif value is None:
                row[key] = ""
            else:
                row[key] = str(value)
        records.append(row)
    return records


def parse_csv(data: bytes) -> list[LineDraft]:
    try:
        frame = pd.read_csv(
            io.BytesIO(data),
            dtype=str,
            keep_default_na=False,
            encoding="utf-8-sig",
        )
    except (UnicodeError, ValueError, pd.errors.ParserError) as exc:
        msg = "CSV не разобран"
        raise RuntimeError(msg) from exc
    return lines_from_records(_records_from_frame(frame), _STATEMENT_SOURCE)


def _table_records(table: object) -> list[dict[str, str]]:
    if not isinstance(table, list) or len(table) < 2:
        return []
    header_row = table[0]
    if not isinstance(header_row, list):
        return []
    headers = [cell.strip() if isinstance(cell, str) else "" for cell in header_row]
    records: list[dict[str, str]] = []
    for raw in table[1:]:
        if not isinstance(raw, list):
            continue
        row: dict[str, str] = {}
        for index, header in enumerate(headers):
            if not header:
                continue
            cell: object = raw[index] if index < len(raw) else ""
            row[header] = cell.strip() if isinstance(cell, str) else ""
        if any(value.strip() for value in row.values()):
            records.append(row)
    return records


def parse_pdf(data: bytes) -> list[LineDraft]:
    tables: list[dict[str, str]] = []
    texts: list[str] = []
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page in pdf.pages:
                extracted: object = page.extract_tables()
                if isinstance(extracted, list):
                    for table in extracted:
                        tables.extend(_table_records(table))
                text: object = page.extract_text()
                if isinstance(text, str) and text.strip():
                    texts.append(text)
    except Exception as exc:
        msg = "PDF не разобран"
        raise RuntimeError(msg) from exc
    if tables:
        return lines_from_records(tables, _STATEMENT_SOURCE)
    if texts:
        return parse_csv("\n".join(texts).encode("utf-8"))
    msg = "Выписка пуста"
    raise RuntimeError(msg)


def parse_statement(data: bytes, kind: str) -> list[LineDraft]:
    normalized = kind.strip().casefold()
    if normalized == "csv":
        return parse_csv(data)
    if normalized == "pdf":
        return parse_pdf(data)
    msg = "Формат выписки должен быть csv или pdf"
    raise RuntimeError(msg)


def _deferred_ingest(reading: GameModeReading) -> IngestResult:
    return IngestResult(
        game_mode=reading.value,
        deferred=True,
        duplicate=None,
        transaction_id=None,
        envelope_id=None,
        balance=None,
        spent=None,
        warnings=None,
    )


def _deferred_statement(reading: GameModeReading) -> StatementResult:
    return StatementResult(
        game_mode=reading.value,
        deferred=True,
        inserted=None,
        duplicates=None,
        envelope_id=None,
        balance=None,
        spent=None,
        warnings=None,
    )


async def _reading(redis: RedisReader) -> GameModeReading:
    return read_game_mode(await redis.get(GAME_MODE_KEY))


async def handle_bank_push(redis: RedisReader, ledger: Ledger, body: object) -> IngestResult:
    """Внутренний приём уже разобранного пуша. При ``GAME_MODE=1`` база не читается."""

    reading = await _reading(redis)
    if reading.active:
        return _deferred_ingest(reading)
    account_id, envelope_id, draft = parse_push(body, _PUSH_SOURCE)
    account, envelope, existing = await ledger.load(account_id, envelope_id)
    plan = plan_lines(
        balance=account.balance,
        spent=envelope.current_spent,
        limit=envelope.monthly_limit,
        existing=existing,
        drafts=[draft],
    )
    if not plan.inserted:
        return IngestResult(
            game_mode=reading.value,
            deferred=False,
            duplicate=True,
            transaction_id=None,
            envelope_id=envelope.id,
            balance=account.balance,
            spent=envelope.current_spent,
            warnings=[],
        )
    await ledger.apply(account_id, envelope_id, plan, datetime.now(UTC))
    booked = plan.inserted[0]
    return IngestResult(
        game_mode=reading.value,
        deferred=False,
        duplicate=False,
        transaction_id=booked.transaction_id,
        envelope_id=envelope.id,
        balance=plan.balance,
        spent=plan.spent,
        warnings=list(plan.warnings),
    )


async def handle_statement(
    redis: RedisReader,
    ledger: Ledger,
    *,
    content: bytes,
    kind: str,
    account_id: UUID,
    envelope_id: UUID,
) -> StatementResult:
    reading = await _reading(redis)
    if reading.active:
        return _deferred_statement(reading)
    drafts = parse_statement(content, kind)
    account, envelope, existing = await ledger.load(account_id, envelope_id)
    plan = plan_lines(
        balance=account.balance,
        spent=envelope.current_spent,
        limit=envelope.monthly_limit,
        existing=existing,
        drafts=drafts,
    )
    if plan.inserted:
        await ledger.apply(account_id, envelope_id, plan, datetime.now(UTC))
    return StatementResult(
        game_mode=reading.value,
        deferred=False,
        inserted=len(plan.inserted),
        duplicates=plan.duplicates,
        envelope_id=envelope.id,
        balance=plan.balance,
        spent=plan.spent,
        warnings=list(plan.warnings),
    )


async def accept_bank_webhook(
    body: object,
    redis: RedisReader,
    ledger: Ledger,
) -> tuple[int, dict[str, object]]:
    """HTTP-обёртка вебхука. Секретов в ответе нет: у пуша их и не задано."""

    try:
        result = await handle_bank_push(redis, ledger, body)
    except RuntimeError as exc:
        return 400, {"detail": str(exc)}
    payload: dict[str, object] = result.model_dump(mode="json")
    return 200, payload


class FinanceTable(DeclarativeBase):
    """Отдельная metadata. ``create_all`` не вызывается: таблицы уже есть в PostgreSQL."""


class AccountRow(FinanceTable):
    """Строка ``finance_accounts``. Набор колонок — тот же, что в ``core/db/models.py``."""

    __tablename__ = "finance_accounts"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    bank_name: Mapped[str] = mapped_column(String, nullable=False)
    account_type: Mapped[str] = mapped_column(String, nullable=False)
    balance: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    currency: Mapped[str] = mapped_column(String, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EnvelopeRow(FinanceTable):
    """Строка ``envelopes``."""

    __tablename__ = "envelopes"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    category_name: Mapped[str] = mapped_column(String, nullable=False)
    monthly_limit: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    current_spent: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)


class TransactionRow(FinanceTable):
    """Строка ``transactions``."""

    __tablename__ = "transactions"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    envelope_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    type_: Mapped[str] = mapped_column("type", String, nullable=False)
    merchant: Mapped[str] = mapped_column(String, nullable=False)
    source: Mapped[str] = mapped_column(String, nullable=False)
    transacted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


def _as_decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    if isinstance(value, str):
        return Decimal(value)
    msg = "Сумма в базе не число"
    raise RuntimeError(msg)


def _as_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    msg = "Время в базе не timestamp"
    raise RuntimeError(msg)


class SqlLedger:
    """Пишет три таблицы ERD в одной сессии. Схему не создаёт и не меняет."""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def load(
        self,
        account_id: UUID,
        envelope_id: UUID,
    ) -> tuple[AccountView, EnvelopeView, set[DedupKey]]:
        async with self._factory() as session:
            return await self._load(session, account_id, envelope_id)

    async def _load(
        self,
        session: AsyncSession,
        account_id: UUID,
        envelope_id: UUID,
    ) -> tuple[AccountView, EnvelopeView, set[DedupKey]]:
        account = await session.get(AccountRow, account_id)
        if account is None:
            msg = "Счёт не найден"
            raise RuntimeError(msg)
        envelope = await session.get(EnvelopeRow, envelope_id)
        if envelope is None:
            msg = "Конверт не найден"
            raise RuntimeError(msg)
        result = await session.execute(
            select(
                TransactionRow.amount,
                TransactionRow.merchant,
                TransactionRow.transacted_at,
            )
        )
        existing: set[DedupKey] = set()
        for amount, merchant, when in result.all():
            if isinstance(merchant, str):
                existing.add(dedup_key(_as_decimal(amount), _as_datetime(when), merchant))
        return (
            AccountView(id=account.id, balance=_as_decimal(account.balance)),
            EnvelopeView(
                id=envelope.id,
                category_name=envelope.category_name,
                monthly_limit=_as_decimal(envelope.monthly_limit),
                current_spent=_as_decimal(envelope.current_spent),
            ),
            existing,
        )

    async def apply(
        self,
        account_id: UUID,
        envelope_id: UUID,
        plan: Plan,
        now: datetime,
    ) -> None:
        if not plan.inserted:
            return
        async with self._factory() as session:
            account = await session.get(AccountRow, account_id)
            envelope = await session.get(EnvelopeRow, envelope_id)
            if account is None:
                msg = "Счёт не найден"
                raise RuntimeError(msg)
            if envelope is None:
                msg = "Конверт не найден"
                raise RuntimeError(msg)
            fresh = await self._load(session, account_id, envelope_id)
            replanned = plan_lines(
                balance=fresh[0].balance,
                spent=fresh[1].current_spent,
                limit=fresh[1].monthly_limit,
                existing=fresh[2],
                drafts=[line.draft for line in plan.inserted],
                new_id=_ids(plan),
            )
            for line in replanned.inserted:
                session.add(
                    TransactionRow(
                        id=line.transaction_id,
                        account_id=account_id,
                        envelope_id=envelope_id,
                        amount=line.draft.amount,
                        type_=line.draft.kind,
                        merchant=line.draft.merchant,
                        source=line.draft.source,
                        transacted_at=line.draft.transacted_at,
                    )
                )
            if replanned.inserted:
                account.balance = replanned.balance
                account.updated_at = now
                envelope.current_spent = replanned.spent
            await session.commit()


def _ids(plan: Plan) -> Callable[[], UUID]:
    pool = iter(line.transaction_id for line in plan.inserted)

    def take() -> UUID:
        return next(pool)

    return take


@asynccontextmanager
async def lifespan(_server: FastMCP[Any]) -> AsyncIterator[dict[str, Any]]:
    database_url = os.environ.get("DATABASE_URL", "")
    engine = open_engine(database_url)
    redis = AsyncRedisReader(open_redis(redis_url_from_env()))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    runtime = Runtime(redis, SqlLedger(factory))
    _runtime_box.runtime = runtime
    try:
        yield {"runtime": runtime}
    finally:
        _runtime_box.runtime = None
        await redis.aclose()
        await engine.dispose()


mcp: FastMCP[Any] = FastMCP("mcp-finance", lifespan=lifespan)


def _runtime(ctx: Context) -> Runtime:
    found: object = ctx.lifespan_context.get("runtime")
    if isinstance(found, Runtime):
        return found
    msg = "PostgreSQL и Redis не подключены"
    raise RuntimeError(msg)


@mcp.custom_route("/internal/bank-push", methods=["POST"], include_in_schema=False)
async def bank_push_route(request: Request) -> Response:
    """Внутренний POST уже разобранного пуша. Снаружи compose порт не публикуется."""

    runtime = _runtime_box.runtime
    if runtime is None:
        return JSONResponse({"detail": "not ready"}, status_code=503)
    try:
        body: object = await request.json()
    except ValueError:
        return JSONResponse({"detail": "invalid json"}, status_code=400)
    status, payload = await accept_bank_webhook(body, runtime.redis, runtime.ledger)
    return JSONResponse(payload, status_code=status)


@mcp.tool
async def ingest_bank_push(
    ctx: Context,
    account_id: str,
    envelope_id: str,
    amount: str,
    merchant: str,
    transacted_at: str,
    type: str = "expense",
) -> IngestResult:
    """Принимает разобранный пуш Android. Дедуп по сумме, времени и магазину."""

    runtime = _runtime(ctx)
    return await handle_bank_push(
        runtime.redis,
        runtime.ledger,
        {
            "account_id": account_id,
            "envelope_id": envelope_id,
            "amount": amount,
            "merchant": merchant,
            "transacted_at": transacted_at,
            "type": type,
        },
    )


@mcp.tool
async def import_bank_statement(
    ctx: Context,
    content_base64: str,
    kind: str,
    account_id: str,
    envelope_id: str,
) -> StatementResult:
    """Разбирает CSV (pandas) или PDF (pdfplumber) и проводит строки тем же дедупом."""

    runtime = _runtime(ctx)
    reading = await _reading(runtime.redis)
    if reading.active:
        return _deferred_statement(reading)
    try:
        content = base64.b64decode(content_base64, validate=True)
    except binascii.Error as exc:
        msg = "content_base64 не base64"
        raise RuntimeError(msg) from exc
    return await handle_statement(
        runtime.redis,
        runtime.ledger,
        content=content,
        kind=kind,
        account_id=_parse_uuid(account_id, "account_id"),
        envelope_id=_parse_uuid(envelope_id, "envelope_id"),
    )


if __name__ == "__main__":
    mcp.run(transport="sse", host="0.0.0.0", port=8000)
