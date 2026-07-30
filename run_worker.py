"""手动触发近线处理：将已完成批次的 status 改回 pending，然后运行 worker"""
import asyncio, sys

async def main():
    from app.database import SessionLocal
    from app.models import ImportBatch, DailyTask
    from app.services.workers.nearline_worker import NearlineWorker

    session = SessionLocal()
    async with session:
        # 把所有 completed 批次的 status 改回 pending
        result = await session.run_sync(
            lambda s: s.query(ImportBatch)
                .filter(ImportBatch.status.in_(['completed', 'done']))
                .update({ImportBatch.status: 'pending'}, synchronize_session=False)
        )
        await session.commit()
        print(f'重置 {result} 个批次为 pending 状态')

    # 运行 worker 直到处理完
    worker = NearlineWorker(mode='rule_only', poll_interval=2)
    session2 = SessionLocal()
    async with session2:
        # 获取第一个待处理的日期
        from sqlalchemy import select
        task_date = await session2.scalar(
            select(ImportBatch.task_date)
            .where(ImportBatch.status == 'pending')
            .order_by(ImportBatch.task_date)
            .limit(1)
        )
    await session2.close()

    if task_date is None:
        print('没有待处理的批次')
        return

    print(f'开始处理任务日期: {task_date}')
    result = await worker.run_until_drained(task_date)
    print(f'处理完成: {result.processed_batches} 个批次, {result.caller_results} 个号码研判结果')

if __name__ == '__main__':
    asyncio.run(main())
