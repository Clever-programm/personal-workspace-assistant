"""Ответы дашбордов по сущностям ERD. encrypted_payload наружу не отдаётся."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from core.db.models import JSONValue


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: UUID
    source: str
    external_id: str
    title: str
    description: str
    status: str
    priority: int
    deadline: datetime
    metadata: JSONValue = Field(validation_alias="metadata_")
    created_at: datetime


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    bank_name: str
    account_type: str
    balance: Decimal
    currency: str
    updated_at: datetime


class EnvelopeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    category_name: str
    monthly_limit: Decimal
    current_spent: Decimal
    period_start: date


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: UUID
    account_id: UUID
    envelope_id: UUID
    amount: Decimal
    type: str = Field(validation_alias="type_")
    merchant: str
    source: str
    transacted_at: datetime


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    platform: str
    external_order_id: str
    item_name: str
    price: Decimal
    status: str
    expected_delivery: datetime
    updated_at: datetime


class PortfolioOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    project_name: str
    role: str
    description: str
    tech_stack: JSONValue
    repo_url: str
    qdrant_point_id: UUID


class ProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    full_name: str
    birth_date: date
    phone: str
    email: str
    telegram_handle: str
    github_url: str
    university: str
    faculty_and_group: str
    t_shirt_size: str
    skills_matrix: JSONValue
    updated_at: datetime


class DocumentOut(BaseModel):
    """Метаданные USER_DOCUMENTS. encrypted_payload остаётся в базе."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    doc_type: str
    file_path: str
    expires_at: date
    is_sensitive: bool
    updated_at: datetime


class DashboardOut(BaseModel):
    tasks: list[TaskOut]
    accounts: list[AccountOut]
    envelopes: list[EnvelopeOut]
    transactions: list[TransactionOut]
    orders: list[OrderOut]
    portfolio: list[PortfolioOut]
    profiles: list[ProfileOut]
    documents: list[DocumentOut]
