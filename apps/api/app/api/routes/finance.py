from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.auth import get_current_user, record_audit
from app.core.database import get_db
from app.models.base import RoleName
from app.models.models import (
    Case,
    FinancialObligation,
    FinancialTransaction,
    Instalment,
    ReconciliationRecord,
    User,
)

router = APIRouter(prefix="/finance", tags=["Financial reconciliation"])
Db = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
FINANCE_ROLES = {RoleName.ADMIN, RoleName.FINANCE_OFFICER}


class InstalmentCreate(BaseModel):
    due_at: datetime
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)

    @field_validator("due_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("due_at must include a timezone")
        return value.astimezone(timezone.utc)


class TransactionCreate(BaseModel):
    case_id: UUID
    obligation_id: UUID | None = None
    transaction_reference: str = Field(min_length=1, max_length=120)
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    currency: str = Field(default="KES", pattern=r"^[A-Z]{3}$")
    transaction_type: Literal["payment", "refund", "adjustment", "other"] = "payment"
    channel: str = Field(min_length=1, max_length=30)
    transaction_at: datetime
    idempotency_key: str = Field(min_length=1, max_length=120)
    notes: str | None = Field(default=None, max_length=5000)

    @field_validator("transaction_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("transaction_at must include a timezone")
        return value.astimezone(timezone.utc)


class ReconcileCreate(BaseModel):
    status: str
    external_reference: str | None = Field(default=None, max_length=120)
    note: str | None = Field(default=None, max_length=5000)


def require_finance_role(user: User) -> None:
    if user.role.name not in FINANCE_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Financial records access required")


async def _require_finance_case_access(db: AsyncSession, case_id: UUID, user: User) -> Case:
    """Verify the case exists and the user holds a finance role. Admin sees all cases."""
    require_finance_role(user)
    case = await db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found")
    return case


def net_transaction_amount():
    return case(
        (FinancialTransaction.transaction_type == "payment", FinancialTransaction.amount),
        (FinancialTransaction.transaction_type == "refund", -FinancialTransaction.amount),
        else_=Decimal("0.00"),
    )


@router.get("/cases/{case_id}/obligations")
async def list_obligations(case_id: UUID, db: Db, user: CurrentUser):
    await _require_finance_case_access(db, case_id, user)
    obligations = await db.scalars(
        select(FinancialObligation).where(FinancialObligation.case_id == case_id).order_by(FinancialObligation.created_at)
    )
    results = []
    for item in obligations:
        net_paid = await db.scalar(
            select(
                func.coalesce(func.sum(net_transaction_amount()), Decimal("0.00"))
            ).where(
                FinancialTransaction.obligation_id == item.id,
                FinancialTransaction.status == "reconciled",
                FinancialTransaction.transaction_type.in_(("payment", "refund")),
            )
        )
        paid = min(max(net_paid, Decimal("0.00")), item.amount)
        results.append({
            "id": str(item.id),
            "case_id": str(item.case_id),
            "agreement_id": str(item.agreement_id) if item.agreement_id else None,
            "amount": str(item.amount),
            "paid": str(paid),
            "remaining": str(item.amount - paid),
            "currency": item.currency,
            "status": item.status,
        })
    return results


@router.post("/obligations/{obligation_id}/instalments", status_code=status.HTTP_201_CREATED)
async def create_instalment(
    obligation_id: UUID, payload: InstalmentCreate, request: Request, db: Db, user: CurrentUser
):
    require_finance_role(user)
    obligation = await db.scalar(
        select(FinancialObligation).where(FinancialObligation.id == obligation_id).with_for_update()
    )
    if not obligation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Financial obligation not found")
    # Verify the obligation's case exists (access is role-wide for finance officers)
    await _require_finance_case_access(db, obligation.case_id, user)
    total = await db.scalar(select(func.coalesce(func.sum(Instalment.amount), 0)).where(
        Instalment.obligation_id == obligation.id
    ))
    if total + payload.amount > obligation.amount:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Instalments exceed the obligation amount")
    instalment = Instalment(obligation_id=obligation.id, due_at=payload.due_at, amount=payload.amount)
    db.add(instalment)
    await record_audit(db, "instalment_created", user.id, request, str(instalment.id))
    await db.commit()
    return {"id": str(instalment.id), "obligation_id": str(obligation.id), "amount": str(instalment.amount), "status": instalment.status}


@router.post("/transactions", status_code=status.HTTP_201_CREATED)
async def record_transaction(
    payload: TransactionCreate, request: Request, db: Db, user: CurrentUser
):
    await _require_finance_case_access(db, payload.case_id, user)
    existing = await db.scalar(select(FinancialTransaction).where(
        FinancialTransaction.idempotency_key == payload.idempotency_key
    ))
    if existing:
        stored_transaction_at = existing.transaction_at
        if stored_transaction_at.tzinfo is None:
            stored_transaction_at = stored_transaction_at.replace(tzinfo=timezone.utc)
        else:
            stored_transaction_at = stored_transaction_at.astimezone(timezone.utc)
        same = (
            existing.case_id == payload.case_id
            and existing.obligation_id == payload.obligation_id
            and existing.amount == payload.amount
            and existing.transaction_reference == payload.transaction_reference
            and existing.currency == payload.currency
            and existing.transaction_type == payload.transaction_type
            and existing.channel == payload.channel
            and stored_transaction_at == payload.transaction_at
            and existing.notes == payload.notes
        )
        if not same:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Idempotency key was already used with different transaction data")
        return {"id": str(existing.id), "status": existing.status, "replayed": True}
    # Case existence already verified by _require_finance_case_access above.
    duplicate_reference = await db.scalar(select(FinancialTransaction.id).where(
        FinancialTransaction.transaction_reference == payload.transaction_reference.strip()
    ))
    if duplicate_reference:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Transaction reference already exists")
    obligation = None
    if payload.obligation_id:
        obligation = await db.scalar(select(FinancialObligation).where(
            FinancialObligation.id == payload.obligation_id
        ).with_for_update())
        if not obligation or obligation.case_id != payload.case_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Obligation not found for this case")
        if obligation.currency != payload.currency:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Transaction and obligation currencies must match")
        net_amount = await db.scalar(
            select(
                func.coalesce(func.sum(net_transaction_amount()), Decimal("0.00"))
            ).where(
                FinancialTransaction.obligation_id == obligation.id,
                FinancialTransaction.status.in_(("recorded", "reconciled")),
                FinancialTransaction.transaction_type.in_(("payment", "refund")),
            )
        )
        available = max(net_amount, Decimal("0.00"))
        if payload.transaction_type == "payment" and available + payload.amount > obligation.amount:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Transaction exceeds the remaining obligation")
        if payload.transaction_type == "refund" and payload.amount > available:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Refund exceeds the amount recorded against this obligation")
    elif payload.transaction_type == "refund":
        net_amount = await db.scalar(
            select(
                func.coalesce(func.sum(net_transaction_amount()), Decimal("0.00"))
            ).where(
                FinancialTransaction.case_id == case.id,
                FinancialTransaction.obligation_id.is_(None),
                FinancialTransaction.currency == payload.currency,
                FinancialTransaction.status.in_(("recorded", "reconciled")),
                FinancialTransaction.transaction_type.in_(("payment", "refund")),
            )
        )
        if payload.amount > max(net_amount, Decimal("0.00")):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Refund exceeds the amount recorded for this case")
    transaction = FinancialTransaction(
        case_id=payload.case_id,
        obligation_id=payload.obligation_id,
        recorded_by_id=user.id,
        transaction_reference=payload.transaction_reference.strip(),
        amount=payload.amount,
        currency=payload.currency,
        transaction_type=payload.transaction_type,
        channel=payload.channel,
        transaction_at=payload.transaction_at.astimezone(timezone.utc),
        idempotency_key=payload.idempotency_key,
        notes=payload.notes,
    )
    db.add(transaction)
    await db.flush()
    await record_audit(db, "financial_transaction_recorded", user.id, request, str(transaction.id))
    await db.commit()
    return {"id": str(transaction.id), "status": transaction.status, "replayed": False}


@router.get("/transactions")
async def list_transactions(db: Db, user: CurrentUser, case_id: UUID | None = None):
    require_finance_role(user)
    statement = select(FinancialTransaction).order_by(FinancialTransaction.transaction_at.desc()).limit(500)
    if case_id:
        statement = statement.where(FinancialTransaction.case_id == case_id)
    transactions = await db.scalars(statement)
    return [
        {
            "id": str(item.id), "case_id": str(item.case_id),
            "obligation_id": str(item.obligation_id) if item.obligation_id else None,
            "reference": item.transaction_reference, "amount": str(item.amount), "currency": item.currency,
            "type": item.transaction_type, "channel": item.channel, "status": item.status,
            "transaction_at": item.transaction_at.isoformat(),
        }
        for item in transactions
    ]


@router.post("/transactions/{transaction_id}/reconcile", status_code=status.HTTP_201_CREATED)
async def reconcile_transaction(
    transaction_id: UUID, payload: ReconcileCreate, request: Request, db: Db, user: CurrentUser
):
    require_finance_role(user)
    if payload.status not in {"reconciled", "disputed"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Status must be reconciled or disputed")
    transaction = await db.scalar(select(FinancialTransaction).where(
        FinancialTransaction.id == transaction_id
    ).with_for_update())
    if not transaction:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found")
    if transaction.status == "reconciled" and payload.status == "disputed":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A reconciled transaction cannot be disputed through this endpoint")
    transaction.status = payload.status
    record = ReconciliationRecord(
        transaction_id=transaction.id,
        reconciled_by_id=user.id,
        status=payload.status,
        external_reference=payload.external_reference,
        note=payload.note,
    )
    db.add(record)
    await record_audit(db, "financial_transaction_reconciled", user.id, request, str(transaction.id))
    await db.commit()
    return {"id": str(record.id), "transaction_id": str(transaction.id), "status": record.status}
