from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DailyTask, ImportBatch, RawSMSRecord
from app.schemas import RawSMS
from app.services.pipeline import Pipeline
from app.core.logging_config import get_logger

logger = get_logger(__name__)


@dataclass(slots=True)
class BatchProcessResult:
    batch_id: int
    task_date: date
    row_count: int


class BatchConsumer:
    def __init__(self, session: AsyncSession, pipeline: Pipeline):
        self.session = session
        self.pipeline = pipeline

    async def _ensure_task(self, task_date: date) -> None:
        existing = await self.session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if existing is not None:
            return
        self.session.add(DailyTask(task_date=task_date, scene_mode=self.pipeline.scene_mode))
        await self.session.commit()

    async def claim_next_batch(self, task_date: date | None = None) -> ImportBatch | None:
        statement = select(ImportBatch).where(ImportBatch.status == "pending")
        if task_date is not None:
            statement = statement.where(ImportBatch.task_date == task_date)
        statement = (
            statement.order_by(ImportBatch.task_date, ImportBatch.daily_batch_no)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        batch = await self.session.scalar(statement)
        if batch is None:
            await self.session.commit()
            logger.debug("无待认领批次")
            return None
        batch.status = "processing"
        batch.locked_at = datetime.now()
        await self.session.commit()
        logger.info(f"认领批次: batch_id={batch.id}, task_date={batch.task_date}")
        return batch

    async def process_one_batch(self, task_date: date | None = None) -> BatchProcessResult | None:
        batch = await self.claim_next_batch(task_date)
        if batch is None:
            return None
        logger.debug(f"处理批次: batch_id={batch.id}, task_date={batch.task_date}")

        started_at = datetime.now()
        try:
            await self._ensure_task(batch.task_date)
            raw_rows = (
                await self.session.scalars(
                    select(RawSMSRecord)
                    .where(RawSMSRecord.batch_id == batch.id, RawSMSRecord.status == "pending")
                    .order_by(RawSMSRecord.row_no)
                )
            ).all()
            rows = [
                RawSMS(
                    caller=row.caller,
                    callee=row.callee,
                    content=row.content,
                    receive_time=row.receive_time,
                    raw_record_id=row.id,
                    batch_id=batch.id,
                )
                for row in raw_rows
            ]
            processed = await self.pipeline.process_batch(rows, batch.task_date, commit=False)
            now = datetime.now()
            for row in raw_rows:
                row.status = "processed"
                row.processed_at = now
            batch.status = "done"
            batch.processed_count = processed
            batch.processed_at = now
            batch.processing_elapsed_ms = int((now - started_at).total_seconds() * 1000)
            batch.error_message = None
            await self.session.commit()
            logger.info(f"批次处理成功: batch_id={batch.id}, 耗时={batch.processing_elapsed_ms}ms, 处理={processed}条")
            return BatchProcessResult(batch_id=batch.id, task_date=batch.task_date, row_count=processed)
        except Exception as exc:
            await self.session.rollback()
            failed = await self.session.get(ImportBatch, batch.id)
            if failed is not None:
                failed.status = "failed"
                failed.retry_count = (failed.retry_count or 0) + 1
                failed.error_message = str(exc)[:2000]
                failed.processed_at = datetime.now()
                failed.processing_elapsed_ms = int((failed.processed_at - started_at).total_seconds() * 1000)
                await self.session.commit()
                logger.error(f"批次处理失败: batch_id={batch.id}, 错误={str(exc)[:200]}")
            raise
