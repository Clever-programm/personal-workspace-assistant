"""REST дашбордов: чтение таблиц ERD. Внешние сайты отсюда не вызываются."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import select

from core.api.deps import DbSession, get_session, require_access
from core.api.schemas import (
    AccountOut,
    DashboardOut,
    DocumentOut,
    EnvelopeOut,
    OrderOut,
    PortfolioOut,
    ProfileOut,
    TaskOut,
    TransactionOut,
)
from core.db.models import (
    Envelope,
    FinanceAccount,
    MarketplaceOrder,
    PortfolioItem,
    Task,
    Transaction,
    UserDocument,
    UserProfile,
)

router = APIRouter(
    prefix="/api/dashboard",
    tags=["dashboard"],
    dependencies=[Depends(require_access)],
)


async def _all(session: DbSession, statement: object) -> list[Any]:
    result = await session.scalars(statement)
    return list(result.all())


@router.get("", response_model=DashboardOut)
async def dashboard(session: DbSession = Depends(get_session)) -> DashboardOut:
    return DashboardOut(
        tasks=await _tasks(session),
        accounts=await _accounts(session),
        envelopes=await _envelopes(session),
        transactions=await _transactions(session),
        orders=await _orders(session),
        portfolio=await _portfolio(session),
        profiles=await _profiles(session),
        documents=await _documents(session),
    )


@router.get("/tasks", response_model=list[TaskOut])
async def tasks(session: DbSession = Depends(get_session)) -> list[TaskOut]:
    return await _tasks(session)


@router.get("/finance/accounts", response_model=list[AccountOut])
async def accounts(session: DbSession = Depends(get_session)) -> list[AccountOut]:
    return await _accounts(session)


@router.get("/finance/envelopes", response_model=list[EnvelopeOut])
async def envelopes(session: DbSession = Depends(get_session)) -> list[EnvelopeOut]:
    return await _envelopes(session)


@router.get("/finance/transactions", response_model=list[TransactionOut])
async def transactions(session: DbSession = Depends(get_session)) -> list[TransactionOut]:
    return await _transactions(session)


@router.get("/marketplaces/orders", response_model=list[OrderOut])
async def orders(session: DbSession = Depends(get_session)) -> list[OrderOut]:
    return await _orders(session)


@router.get("/portfolio", response_model=list[PortfolioOut])
async def portfolio(session: DbSession = Depends(get_session)) -> list[PortfolioOut]:
    return await _portfolio(session)


@router.get("/profile", response_model=list[ProfileOut])
async def profile(session: DbSession = Depends(get_session)) -> list[ProfileOut]:
    return await _profiles(session)


@router.get("/documents", response_model=list[DocumentOut])
async def documents(session: DbSession = Depends(get_session)) -> list[DocumentOut]:
    return await _documents(session)


async def _tasks(session: DbSession) -> list[TaskOut]:
    rows = await _all(session, select(Task).order_by(Task.created_at))
    return [TaskOut.model_validate(row) for row in rows]


async def _accounts(session: DbSession) -> list[AccountOut]:
    rows = await _all(session, select(FinanceAccount).order_by(FinanceAccount.updated_at))
    return [AccountOut.model_validate(row) for row in rows]


async def _envelopes(session: DbSession) -> list[EnvelopeOut]:
    rows = await _all(session, select(Envelope).order_by(Envelope.period_start))
    return [EnvelopeOut.model_validate(row) for row in rows]


async def _transactions(session: DbSession) -> list[TransactionOut]:
    rows = await _all(session, select(Transaction).order_by(Transaction.transacted_at))
    return [TransactionOut.model_validate(row) for row in rows]


async def _orders(session: DbSession) -> list[OrderOut]:
    rows = await _all(session, select(MarketplaceOrder).order_by(MarketplaceOrder.updated_at))
    return [OrderOut.model_validate(row) for row in rows]


async def _portfolio(session: DbSession) -> list[PortfolioOut]:
    rows = await _all(session, select(PortfolioItem).order_by(PortfolioItem.project_name))
    return [PortfolioOut.model_validate(row) for row in rows]


async def _profiles(session: DbSession) -> list[ProfileOut]:
    rows = await _all(session, select(UserProfile).order_by(UserProfile.updated_at))
    return [ProfileOut.model_validate(row) for row in rows]


async def _documents(session: DbSession) -> list[DocumentOut]:
    rows = await _all(session, select(UserDocument).order_by(UserDocument.updated_at))
    return [DocumentOut.model_validate(row) for row in rows]
