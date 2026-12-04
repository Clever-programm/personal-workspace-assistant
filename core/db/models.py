"""ORM-модели по ERD из ARCHITECTURE.md §4.

У сущности USERS в диаграмме нет блока атрибутов: в таблице users оставлен
только первичный ключ, на который ссылаются объявленные user_id.
Связи USERS с TASKS, FINANCE_ACCOUNTS, ENVELOPES, MARKETPLACE_ORDERS и
AGENT_LOGS нарисованы, но user_id в этих сущностях не перечислен — колонка
не добавлялась.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.db.base import Base

type JSONValue = None | bool | int | float | str | list[JSONValue] | dict[str, JSONValue]


def _uuid_pk() -> Mapped[UUID]:
    return mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )


class User(Base):
    """USERS. Атрибуты, кроме ключа для внешних ссылок, в ERD не заданы."""

    __tablename__ = "users"

    id: Mapped[UUID] = _uuid_pk()

    profile: Mapped[UserProfile] = relationship(back_populates="user", lazy="raise")
    documents: Mapped[list[UserDocument]] = relationship(back_populates="user", lazy="raise")
    portfolio_items: Mapped[list[PortfolioItem]] = relationship(
        back_populates="user",
        lazy="raise",
    )


class UserProfile(Base):
    """USER_PROFILE. Связь с USERS один к одному."""

    __tablename__ = "user_profile"

    id: Mapped[UUID] = _uuid_pk()
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id"),
        unique=True,
        nullable=False,
    )
    full_name: Mapped[str] = mapped_column(String, nullable=False)
    birth_date: Mapped[date] = mapped_column(Date, nullable=False)
    phone: Mapped[str] = mapped_column(String, nullable=False)
    email: Mapped[str] = mapped_column(String, nullable=False)
    telegram_handle: Mapped[str] = mapped_column(String, nullable=False)
    github_url: Mapped[str] = mapped_column(String, nullable=False)
    university: Mapped[str] = mapped_column(String, nullable=False)
    faculty_and_group: Mapped[str] = mapped_column(String, nullable=False)
    t_shirt_size: Mapped[str] = mapped_column(String, nullable=False)
    skills_matrix: Mapped[JSONValue] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    user: Mapped[User] = relationship(back_populates="profile", lazy="raise")


class UserDocument(Base):
    """USER_DOCUMENTS."""

    __tablename__ = "user_documents"

    id: Mapped[UUID] = _uuid_pk()
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
    )
    doc_type: Mapped[str] = mapped_column(
        String,
        nullable=False,
        comment="passport | snils | inn | student_id | cv_pdf",
    )
    encrypted_payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    file_path: Mapped[str] = mapped_column(String, nullable=False)
    expires_at: Mapped[date] = mapped_column(Date, nullable=False)
    is_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    user: Mapped[User] = relationship(back_populates="documents", lazy="raise")


class PortfolioItem(Base):
    """PORTFOLIO_ITEMS. qdrant_point_id ссылается на точку Qdrant, не на таблицу PostgreSQL."""

    __tablename__ = "portfolio_items"

    id: Mapped[UUID] = _uuid_pk()
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
    )
    project_name: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    tech_stack: Mapped[JSONValue] = mapped_column(JSONB, nullable=False)
    repo_url: Mapped[str] = mapped_column(String, nullable=False)
    qdrant_point_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)

    user: Mapped[User] = relationship(back_populates="portfolio_items", lazy="raise")


class Task(Base):
    """TASKS."""

    __tablename__ = "tasks"

    id: Mapped[UUID] = _uuid_pk()
    source: Mapped[str] = mapped_column(
        String,
        nullable=False,
        comment="gitlab | university | hackathon | manual",
    )
    external_id: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String,
        nullable=False,
        comment="todo | in_progress | review | done",
    )
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    metadata_: Mapped[JSONValue] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FinanceAccount(Base):
    """FINANCE_ACCOUNTS."""

    __tablename__ = "finance_accounts"

    id: Mapped[UUID] = _uuid_pk()
    bank_name: Mapped[str] = mapped_column(String, nullable=False)
    account_type: Mapped[str] = mapped_column(String, nullable=False)
    balance: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    currency: Mapped[str] = mapped_column(String, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    transactions: Mapped[list[Transaction]] = relationship(
        back_populates="account",
        lazy="raise",
    )


class Envelope(Base):
    """ENVELOPES."""

    __tablename__ = "envelopes"

    id: Mapped[UUID] = _uuid_pk()
    category_name: Mapped[str] = mapped_column(String, nullable=False)
    monthly_limit: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    current_spent: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)

    transactions: Mapped[list[Transaction]] = relationship(
        back_populates="envelope",
        lazy="raise",
    )


class Transaction(Base):
    """TRANSACTIONS."""

    __tablename__ = "transactions"

    id: Mapped[UUID] = _uuid_pk()
    account_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("finance_accounts.id"),
        nullable=False,
    )
    envelope_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("envelopes.id"),
        nullable=False,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    type_: Mapped[str] = mapped_column(
        "type",
        String,
        nullable=False,
        comment="expense | income | transfer",
    )
    merchant: Mapped[str] = mapped_column(String, nullable=False)
    source: Mapped[str] = mapped_column(
        String,
        nullable=False,
        comment="android_push | pdf_statement | manual",
    )
    transacted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    account: Mapped[FinanceAccount] = relationship(back_populates="transactions", lazy="raise")
    envelope: Mapped[Envelope] = relationship(back_populates="transactions", lazy="raise")


class MarketplaceOrder(Base):
    """MARKETPLACE_ORDERS."""

    __tablename__ = "marketplace_orders"

    id: Mapped[UUID] = _uuid_pk()
    platform: Mapped[str] = mapped_column(String, nullable=False)
    external_order_id: Mapped[str] = mapped_column(String, nullable=False)
    item_name: Mapped[str] = mapped_column(String, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    expected_delivery: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgentLog(Base):
    """AGENT_LOGS."""

    __tablename__ = "agent_logs"

    id: Mapped[UUID] = _uuid_pk()
    interface: Mapped[str] = mapped_column(
        String,
        nullable=False,
        comment="mobile_ws | cli | cron",
    )
    user_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    mcp_tool_called: Mapped[str] = mapped_column(String, nullable=False)
    tool_args: Mapped[JSONValue] = mapped_column(JSONB, nullable=False)
    agent_response: Mapped[str] = mapped_column(Text, nullable=False)
    execution_time_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
