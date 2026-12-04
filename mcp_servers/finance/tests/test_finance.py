from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from schemas import IngestResult, StatementResult
from server import (
    AccountView,
    EnvelopeView,
    LineDraft,
    Plan,
    accept_bank_webhook,
    game_mode_active,
    handle_bank_push,
    handle_statement,
    lifespan,
    mcp,
    parse_csv,
    parse_pdf,
    plan_lines,
    warning_levels,
)

ACCOUNT = UUID("00000000-0000-0000-0000-000000000001")
ENVELOPE = UUID("00000000-0000-0000-0000-000000000002")
WHEN = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)


class FakeRedis:
    def __init__(self, value: str | None) -> None:
        self.value = value

    async def get(self, name: str) -> str | None:
        return self.value


class MemoryLedger:
    def __init__(
        self,
        account: AccountView,
        envelope: EnvelopeView,
        existing: set[tuple[Decimal, datetime, str]] | None = None,
    ) -> None:
        self.account = account
        self.envelope = envelope
        self.existing = set(existing or set())
        self.applied = 0

    async def load(
        self,
        account_id: UUID,
        envelope_id: UUID,
    ) -> tuple[AccountView, EnvelopeView, set[tuple[Decimal, datetime, str]]]:
        if account_id != self.account.id:
            msg = "Счёт не найден"
            raise RuntimeError(msg)
        if envelope_id != self.envelope.id:
            msg = "Конверт не найден"
            raise RuntimeError(msg)
        return self.account, self.envelope, set(self.existing)

    async def apply(
        self,
        account_id: UUID,
        envelope_id: UUID,
        plan: Plan,
        now: datetime,
    ) -> None:
        if not isinstance(plan, Plan):
            msg = "plan"
            raise RuntimeError(msg)
        self.applied += 1
        self.account = AccountView(self.account.id, plan.balance)
        self.envelope = EnvelopeView(
            self.envelope.id,
            self.envelope.category_name,
            self.envelope.monthly_limit,
            plan.spent,
        )
        for line in plan.inserted:
            draft = line.draft
            self.existing.add((draft.amount, draft.transacted_at, draft.merchant))
        assert account_id == ACCOUNT
        assert envelope_id == ENVELOPE
        assert now.tzinfo is not None


def _ledger(balance: str = "100", spent: str = "0", limit: str = "100") -> MemoryLedger:
    return MemoryLedger(
        AccountView(ACCOUNT, Decimal(balance)),
        EnvelopeView(ENVELOPE, "еда", Decimal(limit), Decimal(spent)),
    )


def _push(amount: str = "30", merchant: str = "Shop") -> dict[str, object]:
    return {
        "account_id": str(ACCOUNT),
        "envelope_id": str(ENVELOPE),
        "amount": amount,
        "merchant": merchant,
        "transacted_at": "2026-12-04T10:00:00+00:00",
        "type": "expense",
    }


def test_game_mode_is_active_only_for_one() -> None:
    assert game_mode_active("1") is True
    assert game_mode_active("0") is False
    assert game_mode_active(None) is False


def test_warning_levels_at_80_and_100() -> None:
    assert warning_levels(Decimal("79"), Decimal("100")) == ()
    assert warning_levels(Decimal("80"), Decimal("100")) == ("80",)
    assert warning_levels(Decimal("100"), Decimal("100")) == ("80", "100")
    assert warning_levels(Decimal("150"), Decimal("100")) == ("80", "100")


def test_plan_dedup_and_envelope_math() -> None:
    existing = {(Decimal("30"), WHEN, "Shop")}
    draft = LineDraft(Decimal("30"), "Shop", WHEN, "expense", "android_push")
    duplicate = plan_lines(
        balance=Decimal("100"),
        spent=Decimal("50"),
        limit=Decimal("100"),
        existing=existing,
        drafts=[draft],
    )
    assert duplicate.inserted == ()
    assert duplicate.duplicates == 1
    assert duplicate.balance == Decimal("100")
    assert duplicate.warnings == ()

    fresh = LineDraft(Decimal("30"), "Other", WHEN, "expense", "android_push")
    planned = plan_lines(
        balance=Decimal("100"),
        spent=Decimal("50"),
        limit=Decimal("100"),
        existing=existing,
        drafts=[fresh],
    )
    assert planned.balance == Decimal("70")
    assert planned.spent == Decimal("80")
    assert planned.warnings == ("80",)
    assert planned.inserted[0].draft.merchant == "Other"


def test_income_does_not_increase_spent() -> None:
    planned = plan_lines(
        balance=Decimal("100"),
        spent=Decimal("90"),
        limit=Decimal("100"),
        existing=set(),
        drafts=[LineDraft(Decimal("10"), "Pay", WHEN, "income", "android_push")],
    )
    assert planned.balance == Decimal("110")
    assert planned.spent == Decimal("90")
    assert planned.warnings == ()


def test_transfer_is_rejected() -> None:
    with pytest.raises(RuntimeError, match="expense или income"):
        plan_lines(
            balance=Decimal("100"),
            spent=Decimal("0"),
            limit=Decimal("100"),
            existing=set(),
            drafts=[LineDraft(Decimal("1"), "Move", WHEN, "transfer", "android_push")],
        )


def test_server_does_not_import_core() -> None:
    source = Path(__file__).resolve().parents[1].joinpath("server.py").read_text(encoding="utf-8")
    assert "import core" not in source
    assert "from core" not in source


def test_models_reject_unknown_fields() -> None:
    with pytest.raises(ValueError):
        IngestResult.model_validate(
            {
                "game_mode": None,
                "deferred": True,
                "duplicate": None,
                "transaction_id": None,
                "envelope_id": None,
                "balance": None,
                "spent": None,
                "warnings": None,
                "extra": 1,
            }
        )


class ExplodingLedger(MemoryLedger):
    async def load(
        self,
        account_id: UUID,
        envelope_id: UUID,
    ) -> tuple[AccountView, EnvelopeView, set[tuple[Decimal, datetime, str]]]:
        msg = "ledger"
        raise RuntimeError(msg)


@pytest.mark.asyncio
async def test_game_mode_skips_the_ledger() -> None:
    ledger = ExplodingLedger(
        AccountView(ACCOUNT, Decimal("100")),
        EnvelopeView(ENVELOPE, "еда", Decimal("100"), Decimal("0")),
    )
    result = await handle_bank_push(FakeRedis("1"), ledger, {"amount": "nope"})
    assert result == IngestResult(
        game_mode="1",
        deferred=True,
        duplicate=None,
        transaction_id=None,
        envelope_id=None,
        balance=None,
        spent=None,
        warnings=None,
    )
    statement = await handle_statement(
        FakeRedis("1"),
        ledger,
        content=b"amount,merchant,transacted_at\n",
        kind="csv",
        account_id=ACCOUNT,
        envelope_id=ENVELOPE,
    )
    assert statement.deferred is True
    assert ledger.applied == 0


@pytest.mark.asyncio
async def test_push_decreases_balance_and_second_push_is_a_duplicate() -> None:
    ledger = _ledger(spent="70")
    first = await handle_bank_push(FakeRedis("0"), ledger, _push("30"))
    assert first.duplicate is False
    assert first.balance == Decimal("70")
    assert first.spent == Decimal("100")
    assert first.warnings == ["80", "100"]
    assert ledger.applied == 1
    second = await handle_bank_push(FakeRedis(None), ledger, _push("30", " Shop "))
    assert second.duplicate is True
    assert second.balance == Decimal("70")
    assert second.spent == Decimal("100")
    assert second.warnings == []
    assert ledger.applied == 1


@pytest.mark.asyncio
async def test_webhook_rejects_a_bad_amount_without_touching_the_ledger() -> None:
    ledger = _ledger()
    status, payload = await accept_bank_webhook(_push("0"), FakeRedis("0"), ledger)
    assert status == 400
    assert payload == {"detail": "Сумма должна быть положительной"}
    assert ledger.applied == 0


def test_csv_uses_pandas_and_russian_headers() -> None:
    raw = "сумма,магазин,дата\n10.50,Лента,2026-12-04T10:00:00+00:00\n".encode()
    drafts = parse_csv(raw)
    assert drafts == [
        LineDraft(Decimal("10.50"), "Лента", WHEN, "expense", "pdf_statement"),
    ]


def test_csv_without_a_required_column_fails() -> None:
    with pytest.raises(RuntimeError, match="обязательной колонки"):
        parse_csv(b"amount,merchant\n1,Shop\n")


def test_pdf_text_falls_back_to_the_csv_parser() -> None:
    content = _text_pdf(
        [
            "amount,merchant,transacted_at",
            "15.00,Shop,2026-12-04T10:00:00+00:00",
        ]
    )
    drafts = parse_pdf(content)
    assert drafts[0].amount == Decimal("15.00")
    assert drafts[0].merchant == "Shop"
    assert drafts[0].source == "pdf_statement"


@pytest.mark.asyncio
async def test_statement_dedups_inside_one_file() -> None:
    ledger = _ledger(limit="100", spent="0", balance="100")
    csv = (
        b"amount,merchant,transacted_at\n"
        b"80,Shop,2026-12-04T10:00:00+00:00\n"
        b"80,Shop,2026-12-04T10:00:00+00:00\n"
    )
    result = await handle_statement(
        FakeRedis("0"),
        ledger,
        content=csv,
        kind="csv",
        account_id=ACCOUNT,
        envelope_id=ENVELOPE,
    )
    assert result == StatementResult(
        game_mode="0",
        deferred=False,
        inserted=1,
        duplicates=1,
        envelope_id=ENVELOPE,
        balance=Decimal("20"),
        spent=Decimal("80"),
        warnings=["80"],
    )


@pytest.mark.asyncio
async def test_lifespan_builds_runtime_without_a_query(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://personal_os:secret@postgres:5432/personal_os",
    )
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    async with lifespan(mcp) as state:
        assert state["runtime"].redis is not None


@pytest.mark.asyncio
async def test_tools_are_the_named_ones() -> None:
    tools = await mcp.list_tools()
    assert [tool.name for tool in tools] == ["ingest_bank_push", "import_bank_statement"]


def _text_pdf(lines: list[str]) -> bytes:
    commands = ["BT /F1 12 Tf"]
    commands.append("36 120 Td")
    for index, line in enumerate(lines):
        if index:
            commands.append("0 -18 Td")
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"({escaped}) Tj")
    commands.append("ET")
    stream = "\n".join(commands).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 200] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length "
        + str(len(stream)).encode("ascii")
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    chunks = [b"%PDF-1.4\n"]
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(sum(len(chunk) for chunk in chunks))
        chunks.append(f"{number} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref_at = sum(len(chunk) for chunk in chunks)
    xref = [f"xref\n0 {len(objects) + 1}\n".encode("ascii"), b"0000000000 65535 f \n"]
    for offset in offsets[1:]:
        xref.append(f"{offset:010d} 00000 n \n".encode("ascii"))
    trailer = (
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    ).encode("ascii")
    return b"".join(chunks + xref + [trailer])
