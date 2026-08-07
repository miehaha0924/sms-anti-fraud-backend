from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.state import active_pipelines
from app.database import SessionLocal, get_session
from app.models.entities import CallerResult, DailyTask, SMSRecord
from app.models.import_entities import ImportBatch, ImportFile, ImportBatch as ImportBatchModel, RawSMSRecord
from app.services.factory import VALID_MODES, build_pipeline
from app.core.logging_config import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


@router.get("")
async def list_tasks(
    limit: int = Query(100, ge=1),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    """List all tasks."""
    rows = (
        await session.scalars(
            select(DailyTask).order_by(DailyTask.task_date.desc()).limit(limit).offset(offset)
        )
    ).all()

    result = []
    for row in rows:
        # 实时计算统计数据
        total_sms = await session.scalar(
            select(func.count(SMSRecord.id)).where(SMSRecord.task_date == row.task_date)
        ) or 0

        # 从 CallerResult 查询号码统计
        total_callers_result = await session.scalar(
            select(func.count(func.distinct(CallerResult.caller)))
            .where(
                CallerResult.task_date == row.task_date,
                CallerResult.is_intermediate == False
            )
        )
        total_callers = total_callers_result or 0

        spam_callers_result = await session.scalar(
            select(func.count(CallerResult.id))
            .where(
                CallerResult.task_date == row.task_date,
                CallerResult.label == "spam_sender",
                CallerResult.is_intermediate == False
            )
        )
        spam_callers = spam_callers_result or 0

        result.append({
            "task_date": row.task_date,
            "status": row.status,
            "scene_mode": row.scene_mode,
            "input_status": row.input_status,
            "nearline_status": row.nearline_status,
            "day_end_status": row.day_end_status,
            "last_receive_time": row.last_receive_time,
            "total_sms": total_sms,
            "total_callers": total_callers,
            "spam_callers": spam_callers,
            "started_at": row.started_at,
            "finished_at": row.finished_at,
        })
    return result


@router.get("/{task_date}")
async def get_task(task_date: date, session: AsyncSession = Depends(get_session)):
    """Get a specific task by date."""
    row = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
    if row is None:
        logger.warning(f"查询任务 {task_date} 不存在")
        raise HTTPException(404, "任务不存在")
    logger.info(f"查询任务详情: {task_date}, 状态: {row.status}")

    # 实时计算统计数据
    total_sms = await session.scalar(
        select(func.count(SMSRecord.id)).where(SMSRecord.task_date == task_date)
    ) or 0

    total_callers_result = await session.scalar(
        select(func.count(func.distinct(CallerResult.caller)))
        .where(
            CallerResult.task_date == task_date,
            CallerResult.is_intermediate == False
        )
    )
    total_callers = total_callers_result or 0

    spam_callers_result = await session.scalar(
        select(func.count(CallerResult.id))
        .where(
            CallerResult.task_date == task_date,
            CallerResult.label == "spam_sender",
            CallerResult.is_intermediate == False
        )
    )
    spam_callers = spam_callers_result or 0

    # 计算诈骗类型分布
    fraud_type_stats = []
    if row.status == "finished":
        stats_result = await session.execute(
            select(CallerResult.category, func.count(CallerResult.id))
            .where(
                CallerResult.task_date == task_date,
                CallerResult.is_intermediate == False,
                CallerResult.category.isnot(None),
            )
            .group_by(CallerResult.category)
        )
        for cat, count in stats_result.all():
            fraud_type_stats.append({"type": cat, "count": count})

    return {
        "task_date": row.task_date,
        "status": row.status,
        "scene_mode": row.scene_mode,
        "input_status": row.input_status,
        "nearline_status": row.nearline_status,
        "day_end_status": row.day_end_status,
        "last_receive_time": row.last_receive_time,
        "total_sms": total_sms,
        "total_callers": total_callers,
        "spam_callers": spam_callers,
        "fraud_type_stats": fraud_type_stats,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
    }


@router.get("/{task_date}/progress")
async def get_task_progress(task_date: date, session: AsyncSession = Depends(get_session)):
    """Get task progress including batch and record statistics."""
    task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
    if task is None:
        raise HTTPException(404, "任务不存在")

    # Batch statistics
    batch_total = await session.scalar(
        select(func.count(ImportBatch.id)).where(ImportBatch.task_date == task_date)
    ) or 0
    batch_done = await session.scalar(
        select(func.count(ImportBatch.id))
        .where(ImportBatch.task_date == task_date, ImportBatch.status == "done")
    ) or 0
    batch_failed = await session.scalar(
        select(func.count(ImportBatch.id))
        .where(ImportBatch.task_date == task_date, ImportBatch.status == "failed")
    ) or 0
    batch_pending = await session.scalar(
        select(func.count(ImportBatch.id))
        .where(ImportBatch.task_date == task_date, ImportBatch.status.in_(["pending", "processing"]))
    ) or 0

    # Recent batches
    recent = await session.scalars(
        select(ImportBatch)
        .where(ImportBatch.task_date == task_date)
        .order_by(ImportBatch.id.desc())
        .limit(5)
    )
    recent_batches = [
        {
            "id": b.id,
            "daily_batch_no": b.daily_batch_no,
            "status": b.status,
            "row_count": b.row_count,
            "processed_at": b.processed_at.isoformat() if b.processed_at else None,
            "processing_elapsed_ms": b.processing_elapsed_ms,
            "error_message": b.error_message,
        }
        for b in recent
    ]

    # Get real-time progress from active pipeline (memory)
    pipeline_processed = 0
    pipeline_callers = 0
    pipeline_current_batch = None
    for key, pipeline in active_pipelines.items():
        if key[0] == task_date:
            pipeline_processed = pipeline.processed
            pipeline_callers = len(pipeline.aggregator.all_callers())
            if hasattr(pipeline, 'current_batch_id') and pipeline.current_batch_id:
                pipeline_current_batch = pipeline.current_batch_id

    # Calculate record progress from database
    processed_records = await session.scalar(
        select(func.count(RawSMSRecord.id))
        .where(
            RawSMSRecord.file_id.in_(
                select(ImportFile.id).where(ImportFile.task_date == task_date)
            ),
            RawSMSRecord.status == "processed"
        )
    ) or 0

    total_records = await session.scalar(
        select(func.count(RawSMSRecord.id))
        .where(
            RawSMSRecord.file_id.in_(
                select(ImportFile.id).where(ImportFile.task_date == task_date)
            )
        )
    ) or 0

    # Use pipeline count if higher (real-time processing)
    if pipeline_processed > processed_records:
        processed_records = pipeline_processed

    # Calculate progress rate
    if batch_total > 0:
        batch_rate = int(batch_done / batch_total * 100)
    else:
        batch_rate = 0

    # 日终分析进度 - 更详细的估算
    day_end_status = task.day_end_status or "pending"
    day_end_progress = 0
    day_end_detail = ""
    if day_end_status == "done":
        day_end_progress = 100
        day_end_detail = "已完成"
    elif day_end_status == "running":
        # 根据已处理的号码数估算
        judged_callers = await session.scalar(
            select(func.count(CallerResult.id))
            .where(CallerResult.task_date == task_date, CallerResult.is_intermediate == False)
        ) or 0
        if pipeline_callers > 0:
            day_end_progress = min(int(judged_callers / pipeline_callers * 100), 90)
            day_end_detail = f"正在研判号码 ({judged_callers}/{pipeline_callers})"
        else:
            day_end_progress = 50
            day_end_detail = "正在分析..."
    elif day_end_status == "failed":
        day_end_detail = "失败"
    else:
        day_end_detail = "等待开始"

    return {
        "batches": {
            "total": batch_total,
            "done": batch_done,
            "failed": batch_failed,
            "pending": batch_pending,
        },
        "records": {
            "total": total_records,
            "processed": processed_records,
            "rate": batch_rate,
        },
        "recent_batches": recent_batches,
        "pipeline_stats": {
            "processed": pipeline_processed,
            "callers": pipeline_callers,
        },
        "day_end": {
            "status": day_end_status,
            "progress": day_end_progress,
            "detail": day_end_detail,
        },
    }


@router.post("/{task_date}")
async def create_task(task_date: date, mode: str = "rule_only"):
    from datetime import datetime
    from app.schemas import RawSMS

    logger.info(f"创建任务请求: 日期={task_date}, 模式={mode}")

    if mode not in VALID_MODES:
        logger.error(f"无效的任务模式: {mode}")
        raise HTTPException(400, "mode 必须是 rule_only、caller_llm 或 full_llm")

    key = (task_date, mode)

    # 检查数据库中的任务状态
    async with SessionLocal() as db_session:
        task = await db_session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task:
            if task.status == "running":
                # 检查是否有批次正在处理
                batch_result = await db_session.execute(
                    select(ImportBatch).where(
                        ImportBatch.task_date == task_date,
                        ImportBatch.status == "processing"
                    )
                )
                if batch_result.scalars().first():
                    if key in active_pipelines:
                        logger.warning(f"任务已在运行中: {task_date} ({mode})")
                        raise HTTPException(409, "任务已在内存中运行")
                    # 有 running 任务但不在内存中，先重置批次状态再继续
                    logger.info(f"任务 {task_date} 数据库为 running 但不在内存中，将重新接管")
                # else: 继续处理未完成的批次
            elif task.status in ("finished", "failed") or task.nearline_status == "stopped":
                # 重置旧任务状态，准备重新运行
                logger.info(f"重置任务 {task_date} (状态: {task.status}, nearline: {task.nearline_status})，重新运行")
                task.status = "pending"
                task.nearline_status = "pending"
                task.day_end_status = "pending"
                task.input_status = "open"
                task.stop_requested = False
                task.scene_mode = mode
                task.finished_at = None
                await db_session.commit()

    session = SessionLocal()
    pipeline = await build_pipeline(mode, session)
    try:
        await pipeline.start_task(task_date)
        logger.info(f"任务启动成功: {task_date} ({mode})")
    except ValueError as error:
        await session.close()
        logger.error(f"任务启动失败: {task_date} - {error}")
        raise HTTPException(409, str(error)) from error
    except Exception as error:
        await session.close()
        logger.error(f"任务启动异常: {task_date} - {type(error).__name__}: {error}")
        raise HTTPException(500, f"任务启动失败: {error}") from error

    active_pipelines[key] = pipeline

    # 清理旧任务的数据（重新处理）
    # 1. 获取所有批次
    all_batches_result = await session.execute(
        select(ImportBatch).where(ImportBatch.task_date == task_date)
    )
    all_batches = all_batches_result.scalars().all()
    batch_ids = [b.id for b in all_batches]
    status_counts = {}
    for b in all_batches:
        status_counts[b.status] = status_counts.get(b.status, 0) + 1
    logger.info(f"[{task_date}] 批次状态统计: {status_counts}, 总计: {len(all_batches)}")

    if batch_ids:
        logger.info(f"[{task_date}] 清理旧任务数据...")
        # 删除已有的 sms_record
        await session.execute(delete(SMSRecord).where(SMSRecord.batch_id.in_(batch_ids)))
        # 删除已有的 caller_result
        await session.execute(delete(CallerResult).where(CallerResult.task_date == task_date))
        # 重置所有批次的 raw_sms_record 状态
        await session.execute(
            update(RawSMSRecord).where(
                RawSMSRecord.batch_id.in_(batch_ids)
            ).values(status="pending")
        )
        # 重置批次状态
        for batch in all_batches:
            batch.status = "pending"
        await session.commit()
        logger.info(f"[{task_date}] 旧数据清理完成，重置 {len(batch_ids)} 个批次为 pending")

    # 检查是否有批次，没有则需要导入 CSV
    pending_result = await session.execute(
        select(ImportBatch).where(
            ImportBatch.task_date == task_date,
            ImportBatch.status.in_(["pending", "processing"])
        ).order_by(ImportBatch.id)
    )
    batches = pending_result.scalars().all()

    if not batches:
        logger.info(f"[{task_date}] 没有批次，检查是否需要导入 CSV...")
        # 检查是否已有导入文件
        file_result = await session.execute(
            select(ImportFile).where(ImportFile.task_date == task_date)
        )
        existing_files = file_result.scalars().all()
        if not existing_files:
            # 需要导入 CSV
            logger.info(f"[{task_date}] 没有导入文件，开始导入 CSV...")
            from app.services.importer.csv_importer import import_csv_file
            import pathlib
            data_dir = pathlib.Path(__file__).parents[2] / "data"
            csv_files = sorted(data_dir.glob("*.csv"))
            imported_count = 0
            for csv_path in csv_files:
                # 检查 CSV 文件名是否包含日期
                csv_name = csv_path.name
                if str(task_date).replace("-", "") in csv_name.replace("-", "").replace("_", ""):
                    logger.info(f"[{task_date}] 导入 CSV: {csv_name}")
                    try:
                        summary = await import_csv_file(session, csv_path)
                        logger.info(f"[{task_date}] CSV 导入完成: {summary.valid_rows} 行, {summary.batch_count} 批次")
                        imported_count += 1
                    except Exception as e:
                        logger.error(f"[{task_date}] CSV 导入失败: {csv_path.name}, {e}")
            if imported_count == 0:
                logger.warning(f"[{task_date}] 没有找到匹配的 CSV 文件")
        else:
            logger.info(f"[{task_date}] 已有 {len(existing_files)} 个导入文件")

        # 重新查询批次
        pending_result = await session.execute(
            select(ImportBatch).where(
                ImportBatch.task_date == task_date,
                ImportBatch.status.in_(["pending", "processing"])
            ).order_by(ImportBatch.id)
        )
        batches = pending_result.scalars().all()

    processed_count = 0  # 初始化 processed_count

    logger.info(f"[{task_date}] 共有 {len(batches)} 个待处理批次")

    if batches:
        batch_ids = [b.id for b in batches]

        for batch_id in batch_ids:
            batch = await session.get(ImportBatch, batch_id)
            if batch is None:
                continue

            raw_result = await session.scalars(
                select(RawSMSRecord).where(
                    RawSMSRecord.batch_id == batch_id,
                    RawSMSRecord.status == "pending"
                ).order_by(RawSMSRecord.row_no)
            )
            raw_rows = raw_result.all()
            if not raw_rows:
                batch.status = "done"
                await session.commit()
                continue

            batch.status = "processing"
            batch.locked_at = datetime.now()
            await session.commit()

            try:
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
                await session.commit()
                logger.info(f"批次 {batch_id} 处理完成: {processed} 条")
            except Exception as e:
                await session.rollback()
                batch.status = "failed"
                batch.error_message = str(e)[:500]
                await session.commit()
                logger.error(f"批次 {batch_id} 处理失败: {e}")
                # 更新任务状态为失败
                task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
                if task:
                    task.status = "failed"
                    task.finished_at = datetime.now()
                    await session.commit()
                # 返回错误给前端
                raise HTTPException(500, f"批次处理失败: {e}") from e

        logger.info(f"自动处理完成，共处理 {processed_count} 条记录")
    else:
        logger.info(f"没有待处理的批次，跳过批次处理")

    # 批次处理完成后，执行日终分析
    logger.info(f"开始日终分析: {task_date}")
    try:
        # 更新输入状态（注意：不设置 day_end_status，让它保持 pending，以便中断后可被 DayEndWorker 接管）
        task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task:
            task.input_status = "closed"
            task.nearline_status = "done"
            task.total_sms = processed_count
            await session.commit()
            logger.info(f"更新任务状态: input_status=closed, nearline_status=done, day_end_status=pending")

        # 调用 pipeline 的 finish_task 执行号码研判
        logger.info(f"执行号码研判...")
        await pipeline.finish_task(task_date)
        logger.info(f"号码研判完成")

        # 执行完整的日终分析（生成报告、聚类等）
        logger.info(f"执行分析报告生成...")
        from app.services.day_end import run_day_end_analysis
        analysis_result = await run_day_end_analysis(pipeline.session, task_date)
        logger.info(f"分析报告生成完成: {analysis_result}")

        # 在 pipeline.session 中更新最终状态
        task = await pipeline.session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task:
            task.day_end_status = "done"
            task.day_end_finished_at = datetime.now()
            task.day_end_elapsed_ms = int((datetime.now() - task.day_end_started_at).total_seconds() * 1000) if task.day_end_started_at else None
            task.status = "finished"
            task.finished_at = datetime.now()
            await pipeline.session.commit()
            logger.info(f"任务全部完成: {task_date}")
        await session.close()
        return {"task_date": task_date, "mode": mode, "status": "finished", "phase": "completed", "analysis": analysis_result}
    except Exception as e:
        logger.error(f"日终分析失败: {e}")
        task = await pipeline.session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task:
            task.day_end_status = "failed"
            task.day_end_error = str(e)[:500]
            task.status = "failed"
            await pipeline.session.commit()
        await session.close()
        raise HTTPException(500, f"日终分析失败: {e}") from e


@router.post("/{task_date}/finish")
async def finish_task(task_date: date, mode: str = "rule_only"):
    # 通过数据库标志通知 Worker 停止任务
    async with SessionLocal() as session:
        result = await session.execute(
            update(DailyTask)
            .where(DailyTask.task_date == task_date)
            .values(stop_requested=True)
        )
        await session.commit()
        if result.rowcount == 0:
            logger.warning(f"停止任务失败，任务不存在: {task_date}")
            raise HTTPException(404, "运行中的任务不存在")
        logger.info(f"已发送停止任务信号: {task_date}")
    return {"status": "stopping", "message": "停止信号已发送"}
