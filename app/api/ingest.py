from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.state import active_pipelines
from app.schemas import RawSMS


router = APIRouter(prefix="/api/ingest", tags=["ingest"])


class SMSInput(BaseModel):
    caller: str
    callee: str | None = None
    content: str | None = None
    receive_time: datetime | None = None


@router.post("/{task_date}")
async def ingest(task_date: date, messages: list[SMSInput], mode: str = "rule_only"):
    pipeline = active_pipelines.get((task_date, mode))
    if pipeline is None:
        raise HTTPException(404, "请先创建对应日期和模式的任务")
    rows = [RawSMS(**item.model_dump()) for item in messages]
    count = await pipeline.process_batch(rows, task_date)
    return {"accepted": count, **pipeline.stats()}
