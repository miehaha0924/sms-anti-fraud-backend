"""常驻 worker: 每隔 5 秒检查并处理 pending 批次（Windows 兼容版，mode 从数据库实时读取）"""
import asyncio, logging, sys

async def main():
    from app.database import SessionLocal
    from app.models import ImportBatch, RawSMSRecord, DailyTask, WorkerModeConfig
    from app.schemas import RawSMS
    from app.services.factory import build_pipeline
    from sqlalchemy import select
    from datetime import datetime

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        stream=sys.stdout,
    )
    logger = logging.getLogger("worker")

    session_factory = SessionLocal
    processed_total = 0
    batch_count = 0
    tick = 0

    async def _current_mode(sess) -> str:
        config = await sess.scalar(select(WorkerModeConfig).limit(1))
        return config.mode if config else "caller_llm"

    while True:
        session = session_factory()
        try:
            tick += 1
            result = await session.execute(
                select(ImportBatch)
                .join(RawSMSRecord, RawSMSRecord.batch_id == ImportBatch.id)
                .where(ImportBatch.status == "pending", RawSMSRecord.status == "pending")
                .group_by(ImportBatch.id)
            )
            batches = result.scalars().all()

            if not batches:
                if tick % 12 == 0:  # 每分钟打印一次
                    logger.info(f"无待处理批次，5秒后重试 (已处理 {batch_count} 批次, {processed_total} 条记录)")
                await asyncio.sleep(5)
                continue

            batch = batches[0]
            mode = await _current_mode(session)
            logger.info(f">>> 处理批次 id={batch.id} date={batch.task_date} mode={mode}")

            # 确保 DailyTask 存在
            task = await session.scalar(select(DailyTask).where(DailyTask.task_date == batch.task_date))
            if not task:
                session.add(DailyTask(task_date=batch.task_date, scene_mode=mode, status="running"))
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
                logger.info(f"批次 {batch.id} 无待处理记录")
                await asyncio.sleep(1)
                continue

            # 构建 pipeline（每次从数据库读取最新 mode）
            pipeline = await build_pipeline(mode, session)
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
                processed = await pipeline.process_batch(rows, batch.task_date, commit=True)
                now = datetime.now()
                for r in raw_rows:
                    r.status = "processed"
                    r.processed_at = now
                batch.status = "done"
                batch.processed_at = now
                batch.processing_elapsed_ms = int((now - started).total_seconds() * 1000)
                batch.error_message = None
                await session.commit()
                logger.info(f"OK batch {batch.id}: {processed} 条, {batch.processing_elapsed_ms}ms")
                processed_total += processed
                batch_count += 1
            except Exception as e:
                await session.rollback()
                batch.status = "failed"
                batch.error_message = str(e)[:500]
                batch.processed_at = datetime.now()
                await session.commit()
                logger.error(f"FAIL batch {batch.id}: {e}")
        except Exception as e:
            logger.error(f"Worker 循环异常: {e}")
        finally:
            await session.close()
            await asyncio.sleep(1)

if __name__ == "__main__":
    asyncio.run(main())
