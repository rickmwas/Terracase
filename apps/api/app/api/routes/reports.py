from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import case as sql_case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.auth import get_current_user
from app.core.database import get_db
from app.models.base import RoleName
from app.models.models import (
    Case,
    CaseStatus,
    Complaint,
    FinancialTransaction,
    User,
)

router = APIRouter(prefix="/reports", tags=["Analytics and reporting"])
Db = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]

_NET_EXPR = sql_case(
    (FinancialTransaction.transaction_type == "payment", FinancialTransaction.amount),
    (FinancialTransaction.transaction_type == "refund", -FinancialTransaction.amount),
    else_=Decimal("0.00"),
)
_PAYMENTS_EXPR = sql_case(
    (FinancialTransaction.transaction_type == "payment", FinancialTransaction.amount),
    else_=Decimal("0.00"),
)
_REFUNDS_EXPR = sql_case(
    (FinancialTransaction.transaction_type == "refund", FinancialTransaction.amount),
    else_=Decimal("0.00"),
)


@router.get("/overview")
async def overview(db: Db, user: CurrentUser):
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER, RoleName.HUDUMA_STAFF}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Reporting permissions required")
    complaint_counts = await db.execute(
        select(Complaint.status, func.count(Complaint.id)).group_by(Complaint.status)
    )
    case_counts = await db.execute(select(Case.status, func.count(Case.id)).group_by(Case.status))
    recent = await db.scalar(select(func.count(Complaint.id)).where(
        Complaint.created_at >= datetime.now(timezone.utc) - timedelta(days=30)
    ))
    overdue = await db.scalar(select(func.count(Case.id)).where(
        Case.deadline < datetime.now(timezone.utc),
        Case.status.not_in((CaseStatus.RESOLVED, CaseStatus.CLOSED)),
    ))
    money = await db.execute(
        select(
            FinancialTransaction.currency,
            func.sum(_NET_EXPR).label("net_collected"),
            func.sum(_PAYMENTS_EXPR).label("gross_payments"),
            func.sum(_REFUNDS_EXPR).label("total_refunds"),
        )
        .where(FinancialTransaction.status == "reconciled")
        .group_by(FinancialTransaction.currency)
    )
    return {
        "complaints_by_status": {status.value: count for status, count in complaint_counts},
        "cases_by_status": {status.value: count for status, count in case_counts},
        "complaints_last_30_days": recent or 0,
        "overdue_cases": overdue or 0,
        "financials_by_currency": [
            {
                "currency": currency,
                "net_collected": str(net or 0),
                "gross_payments": str(payments or 0),
                "total_refunds": str(refunds or 0),
            }
            for currency, net, payments, refunds in money
        ],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/complaints")
async def complaint_report(db: Db, user: CurrentUser, from_date: datetime | None = None, to_date: datetime | None = None):
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER, RoleName.HUDUMA_STAFF}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Reporting permissions required")
    if from_date and to_date and from_date > to_date:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="from_date must be before to_date")
    statement = select(Complaint.category, Complaint.status, func.count(Complaint.id)).group_by(
        Complaint.category, Complaint.status
    )
    if from_date:
        statement = statement.where(Complaint.created_at >= from_date)
    if to_date:
        statement = statement.where(Complaint.created_at <= to_date)
    rows = await db.execute(statement)
    return [
        {"category": category, "status": state.value, "count": count}
        for category, state, count in rows
    ]
