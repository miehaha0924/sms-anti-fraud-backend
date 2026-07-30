"""常驻批次处理 worker，随 FastAPI 启动"""
import asyncio
import logging
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import SessionLocal
from app.models import DailyTask, ImportBatch, RawSMSRecord
from app.schemas import RawSMS
from app.services.factory import build_pipeline

logger = logging.getLogger("batch_worker")


async def process_batch(session: AsyncSession, batch: ImportBatch) -> int:
    task_date = batch.task_date

    # 确保 DailyTask 存在
    task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
    if not task:
        session.add(DailyTask(task_date=task_date, scene_mode="rule_only", status="running"))
        await session.commit()

    # 标记 processing
    batch.status = "processing"
    batch.locked_at = datetime.now()
    await session.commit()

    # 读取 raw records
    raw_rows = (await session.scalars(
        select(RawSMSRecord)
        .where(RawSMSRecord.batch_id == batch.id, RawSMSRecord.status == "pending")
        .order_by(RawSMSRecord.row_no)
    )).all()

    if not raw_rows:
        batch.status = "done"
        batch.processed_at = datetime.now()
        await session.commit()
        logger.info(f"[Worker] batch {batch.id} 空批次")
        return 0

    # 构建 pipeline
    pipeline = await build_pipeline("rule_only", session)
    rows = [
        RawSMS(
            caller=r.caller, callee=r.callee, content=r.content,
            receive_time=r.receive_time,
            raw_record_id=r.id, batch_id=r.batch_id,
        )
        for r in raw_rows
    ]

    started = datetime.now()
    try:
        processed = await pipeline.process_batch(rows, task_date, commit=True)
        now = datetime.now()
        for r in raw_rows:
            r.status = "processed"
            r.processed_at = now
        batch.status = "done"
        batch.processed_at = now
        batch.processing_elapsed_ms = int((now - started).total_seconds() * 1000)
        batch.error_message = None
        await session.commit()
        logger.info(f"[Worker] batch {batch.id} 完成: {processed} 条, {batch.processing_elapsed_ms}ms")
        return processed
    except Exception as e:
        await session.rollback()
        batch.status = "failed"
        batch.error_message = str(e)[:500]
        batch.processed_at = datetime.now()
        await session.commit()
        logger.error(f"[Worker] batch {batch.id} 失败: {e}")
        raise


async def update_task_status(session: AsyncSession, task_date):
    task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
    if not task or task.input_status not in ("open", "closing"):
        return

    total = await session.scalar(
        select(func.count(ImportBatch.id)).where(ImportBatch.task_date == task_date)) or 0
    done = await session.scalar(
        select(func.count(ImportBatch.id)).where(ImportBatch.task_date == task_date, ImportBatch.status == "done")) or 0
    failed = await session.scalar(
        select(func.count(ImportBatch.id)).where(ImportBatch.task_date == task_date, ImportBatch.status == "failed")) or 0

    if total > 0 and done + failed >= total:
        if task.input_status == "open":
            task.input_status = "closed"
            task.nearline_status = "done"
            task.nearline_locked_at = datetime.now()
            await session.commit()
            logger.info(f"Task {task_date} 所有批次处理完毕: input_status=closed, nearline_status=done")


async def worker_loop():
    logger.info("批次处理 Worker 启动（自动处理 ImportBatch")
    while True:
        session = SessionLocal()
        try:
            result = await session.execute(
                select(ImportBatch)
                .join(RawSMSRecord, RawSMSRecord.batch_id == ImportBatch.id)
                .where(ImportBatch.status == "pending", RawSMSRecord.status == "pending")
                .group_by(ImportBatch.id)
            )
            batches = result.scalars().all()

            if batches:
                batch = batches[0]
                task_date = batch.task_date
                logger.info(f"[Worker] 认领批次 id={batch.id} date={task_date}")
                await process_batch(session, batch)
                await update_task_status(session, task_date)
            else:
                await asyncio.sleep(3)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[Worker] 异常: {e}")
            await asyncio.sleep(5)
        finally:
            await session.close()
