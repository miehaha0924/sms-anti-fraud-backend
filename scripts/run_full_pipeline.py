#!/usr/bin/env python3
"""
完整自动化流程：一键导入CSV，分析数据
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import asyncio
import pathlib
from datetime import datetime

from sqlalchemy import select, func

from app.database import SessionLocal
from app.models import DailyTask, ImportFile, ImportBatch, RawSMSRecord
from app.models.import_entities import ImportBatch as ImportBatchModel, ImportFile as ImportFileModel
from app.services.importer.csv_importer import import_csv_file
from app.services.factory import build_pipeline


async def import_all_csv():
    """导入所有CSV文件到数据库"""
    data_dir = pathlib.Path(__file__).parents[1] / "data"
    csv_files = sorted(data_dir.glob("*.csv"))

    print(f"\n{'='*60}")
    print("步骤1: 导入CSV文件到数据库")
    print(f"{'='*60}")

    if not csv_files:
        print("  没有找到CSV文件！")
        return []

    imported = []
    for csv_path in csv_files:
        async with SessionLocal() as session:
            existing = await session.scalar(
                select(ImportFileModel).where(ImportFileModel.filename == csv_path.name)
            )
            if existing:
                print(f"  跳过 (已导入): {csv_path.name}")
                continue

            summary = await import_csv_file(session, csv_path)
            print(f"  导入成功: {csv_path.name}")
            print(f"    -> 有效行: {summary.valid_rows}, 无效行: {summary.invalid_rows}, 批次: {summary.batch_count}")
            imported.append((csv_path.name, summary.batch_count))

    return imported


async def run_task_for_date(task_date: str, mode: str = "rule_only"):
    """为指定日期运行任务"""
    print(f"\n{'='*60}")
    print(f"步骤2: 执行任务 {task_date} (模式: {mode})")
    print(f"{'='*60}")

    session = SessionLocal()
    pipeline = await build_pipeline(mode, session)

    try:
        await pipeline.start_task(task_date)
        print(f"  任务启动成功")
    except Exception as e:
        print(f"  任务启动: {e}")

    # 处理所有pending批次
    pending_result = await session.execute(
        select(ImportBatchModel).where(
            ImportBatchModel.task_date == task_date,
            ImportBatchModel.status.in_(["pending", "processing"])
        ).order_by(ImportBatchModel.id)
    )
    batches = pending_result.scalars().all()

    if not batches:
        print(f"  没有待处理的批次")
        return

    print(f"  发现 {len(batches)} 个待处理批次，开始处理...")

    processed_count = 0
    batch_ids = [b.id for b in batches]

    for batch_id in batch_ids:
        batch = session.get(ImportBatchModel, batch_id)
        if batch is None:
            continue

        raw_result = session.scalars(
            select(RawSMSRecord).where(
                RawSMSRecord.batch_id == batch_id,
                RawSMSRecord.status == "pending"
            ).order_by(RawSMSRecord.row_no)
        )
        raw_rows = raw_result.all()

        if not raw_rows:
            batch.status = "done"
            session.commit()
            continue

        batch.status = "processing"
        batch.locked_at = datetime.now()
        session.commit()

        try:
            from app.schemas import RawSMS
            rows = [
                RawSMS(
                    caller=r.caller, callee=r.callee, content=r.content,
                    receive_time=r.receive_time,
                    raw_record_id=r.id, batch_id=r.batch_id,
                )
                for r in raw_rows
            ]
            processed = await pipeline.process_batch(rows, task_date, commit=True)
            processed_count += processed

            for r in raw_rows:
                r.status = "processed"
            batch.status = "done"
            batch.processed_at = datetime.now()
            session.commit()
            print(f"    批次 {batch_id}: 处理 {processed} 条")
        except Exception as e:
            session.rollback()
            batch.status = "failed"
            batch.error_message = str(e)[:500]
            session.commit()
            print(f"    批次 {batch_id}: 失败 - {e}")

    print(f"\n  处理完成: 共 {processed_count} 条记录")

    # 更新任务状态
    task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
    if task:
        task.input_status = "closed"
        task.nearline_status = "done"
        task.total_sms = processed_count
        task.status = "finished"
        await session.commit()
        print(f"  任务状态已更新: finished")


async def show_summary():
    """显示数据汇总"""
    print(f"\n{'='*60}")
    print("步骤3: 数据汇总")
    print(f"{'='*60}")

    async with SessionLocal() as session:
        tasks = await session.scalars(select(DailyTask))
        print(f"  总任务数: {len(tasks.all())}")

        files = await session.scalars(select(ImportFileModel))
        print(f"  总文件数: {len(files.all())}")

        batches = await session.scalars(select(ImportBatchModel))
        batch_list = batches.all()
        status_counts = {}
        for b in batch_list:
            status_counts[b.status] = status_counts.get(b.status, 0) + 1
        print(f"  总批次: {len(batch_list)}, 状态: {status_counts}")

        total_records = await session.scalar(select(func.count(RawSMSRecord.id)))
        processed_records = await session.scalar(
            select(func.count(RawSMSRecord.id)).where(RawSMSRecord.status == "processed")
        )
        print(f"  总短信记录: {total_records}, 已处理: {processed_records}")


async def main():
    print("\n" + "="*60)
    print("短信分析平台 - 完整自动化流程")
    print("="*60)

    # 步骤1: 导入CSV
    await import_all_csv()

    # 步骤2: 执行所有日期的任务
    print(f"\n{'='*60}")
    print("步骤2: 执行所有日期的任务")
    print(f"{'='*60}")

    async with SessionLocal() as session:
        result = await session.execute(
            select(func.distinct(ImportBatchModel.task_date))
        )
        dates = result.scalars().all()

    for task_date in sorted(dates):
        pending_result = await session.execute(
            select(ImportBatchModel).where(
                ImportBatchModel.task_date == task_date,
                ImportBatchModel.status.in_(["pending", "processing"])
            )
        )
        pending_batches = pending_result.scalars().all()
        pending_count = len(pending_batches)

        if pending_count > 0:
            print(f"\n  日期 {task_date}: {pending_count} 个待处理批次")
            await run_task_for_date(str(task_date))
        else:
            print(f"\n  日期 {task_date}: 没有待处理的批次，跳过")

    # 步骤3: 显示汇总
    await show_summary()

    print("\n" + "="*60)
    print("完成!")
    print("="*60 + "\n")


if __name__ == "__main__":
    asyncio.run(main())
