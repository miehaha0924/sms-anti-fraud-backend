from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.models import CallerExternalEvidence


router = APIRouter(prefix="/api/external/caller-evidence", tags=["external-evidence"])


def _payload(row: CallerExternalEvidence) -> dict:
    return {
        "task_date": row.task_date,
        "caller": row.caller,
        "is_intermediate": row.is_intermediate,
        "judged_sms_total": row.judged_sms_total,
        "risk_level": row.risk_level,
        "category": row.category,
        "confidence": row.confidence,
        "method": row.method,
        "evidence": row.evidence,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


@router.get("")
async def get_external_caller_evidence_list(
    task_date: date,
    risk_level: str | None = None,
    intermediate: bool = False,
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    statement = select(CallerExternalEvidence).where(
        CallerExternalEvidence.task_date == task_date,
        CallerExternalEvidence.is_intermediate.is_(intermediate),
    )
    if risk_level is not None:
        statement = statement.where(CallerExternalEvidence.risk_level == risk_level)
    rows = (
        await session.scalars(
            statement.order_by(CallerExternalEvidence.id).limit(limit).offset(offset)
        )
    ).all()
    return [_payload(row) for row in rows]


@router.get("/{caller}")
async def get_external_caller_evidence(
    caller: str,
    task_date: date,
    intermediate: bool = False,
    session: AsyncSession = Depends(get_session),
):
    row = await session.scalar(
        select(CallerExternalEvidence).where(
            CallerExternalEvidence.task_date == task_date,
            CallerExternalEvidence.caller == caller,
            CallerExternalEvidence.is_intermediate.is_(intermediate),
        )
    )
    if row is None:
        raise HTTPException(404, "对外统计证据不存在")
    return _payload(row)
