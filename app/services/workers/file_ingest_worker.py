from __future__ import annotations

import asyncio
import time as time_module
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging_config import get_logger
from app.database import SessionLocal
from app.models import DailyTask, ImportBatch, ImportFile, RawSMSRecord, SMSRecord, WorkerModeConfig
from app.services.importer.batch_builder import DEFAULT_INTERVAL_SECONDS
from app.services.importer.csv_importer import (
    has_close_signal,
    import_csv_file,
    infer_task_date,
    receive_time_bounds,
)
from app.services.importer.csv_parser import file_sha256, parse_csv
from config.settings import settings


@dataclass(slots=True)
class FileIngestResult:
    status: str
    source_path: str
    filename: str
    file_id: int | None = None
    task_date: str | None = None
    batch_count: int = 0
    error: str | None = None


class FileIngestWorker:
    def __init__(
        self,
        inbox: str | Path,
        *,
        session_factory: async_sessionmaker[AsyncSession] = SessionLocal,
        processing_dir: str | Path | None = None,
        failed_dir: str | Path | None = None,
        scene_mode: str | None = None,
        stable_seconds: float = 5,
        poll_interval: float = 5,
        interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    ):
        self.inbox = Path(inbox)
        self.session_factory = session_factory
        self.processing_dir = Path(processing_dir) if processing_dir else self.inbox / "processing"
        self.failed_dir = Path(failed_dir) if failed_dir else self.inbox / "failed"
        self._scene_mode = scene_mode  # None = 从 DB 实时读取
        self.stable_seconds = stable_seconds
        self.poll_interval = poll_interval
        self.interval_seconds = interval_seconds

    def _candidate_files(self) -> list[Path]:
        if not self.inbox.exists():
            return []
        now = time_module.time()
        candidates = []
        for path in self.inbox.iterdir():
            if not path.is_file():
                continue
            name = path.name
            lower = name.lower()
            if name.startswith(".") or not lower.endswith(".csv"):
                continue
            if lower.endswith((".part", ".tmp", ".processing")):
                continue
            stat = path.stat()
            if now - stat.st_mtime < self.stable_seconds:
                continue
            candidates.append(path)
        return sorted(candidates, key=lambda item: (item.stat().st_mtime, item.name))

    def _unique_target(self, directory: Path, filename: str) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / filename
        if not target.exists():
            return target
        stem = target.stem
        suffix = target.suffix
        for index in range(1, 1000):
            candidate = directory / f"{stem}.{index}{suffix}"
            if not candidate.exists():
                return candidate
        raise RuntimeError(f"无法为 {filename} 生成唯一处理路径")

    def claim_file(self, path: Path) -> Path:
        claimed = self._unique_target(self.processing_dir, path.name)
        path.replace(claimed)
        return claimed

    async def _ensure_task(self, session: AsyncSession, task_date) -> DailyTask:
        task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task is None:
            config = await session.scalar(select(WorkerModeConfig).limit(1))
            scene_mode = config.mode if config else "caller_llm"
            task = DailyTask(task_date=task_date, scene_mode=scene_mode)
            session.add(task)
            await session.flush()
        return task

    async def _reject_late_or_closed_file(self, session: AsyncSession, path: Path) -> None:
        digest = file_sha256(path)
        existing = await session.scalar(select(ImportFile).where(ImportFile.file_sha256 == digest))
        if existing is not None:
            return

        parsed = parse_csv(path)
        task_date = infer_task_date(parsed)
        _, max_receive_time = receive_time_bounds(parsed.rows)
        task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task is None:
            return

        # 过期日期文件：跳过关闭检查，允许导入
        if task_date < datetime.now().date():
            return

        close_signal = has_close_signal(task_date, max_receive_time)
        if task.input_status == "closed" or (task.input_status == "closing" and not close_signal):
            raise ValueError(f"{path.name} 是 {task_date} 的迟到文件，当前输入状态为 {task.input_status}")

    async def mark_closing_if_time_cutoff_seen(self, session: AsyncSession, file_id: int, task_date) -> None:
        task = await self._ensure_task(session, task_date)
        batches = (
            await session.scalars(select(ImportBatch).where(ImportBatch.file_id == file_id).order_by(ImportBatch.daily_batch_no))
        ).all()
        max_receive_time = max((batch.max_receive_time for batch in batches if batch.max_receive_time), default=None)
        if max_receive_time is not None and (task.last_receive_time is None or max_receive_time > task.last_receive_time):
            task.last_receive_time = max_receive_time

        # 过期日期：文件日期已过当天，自动关闸
        if task_date < datetime.now().date():
            if task.input_status == "open":
                task.input_status = "closing"
                max_batch_no = max((b.daily_batch_no for b in batches), default=None)
                if max_batch_no is not None:
                    task.close_after_batch_no = max_batch_no
                task.input_close_reason = "past_date_auto"
                return

        close_batches = [batch.daily_batch_no for batch in batches if batch.has_close_signal]
        if close_batches:
            task.input_status = "closing"
            task.close_after_batch_no = max(close_batches)
            task.input_close_reason = "time_cutoff"

    async def import_claimed_file(self, path: Path) -> FileIngestResult:
        async with self.session_factory() as session:
            await self._reject_late_or_closed_file(session, path)
            summary = await import_csv_file(session, path, interval_seconds=self.interval_seconds, commit=False)
            if summary.reused:
                await session.rollback()
                return FileIngestResult(
                    status="duplicate",
                    source_path=str(path),
                    filename=summary.filename,
                    file_id=summary.file_id,
                    task_date=str(summary.task_date),
                    batch_count=summary.batch_count,
                )
            past_date = summary.task_date < datetime.now().date()
            await self.mark_closing_if_time_cutoff_seen(session, summary.file_id, summary.task_date)

            # 过期日期：只有在任务还未处理时才触发批次处理
            if past_date:
                await session.commit()
                # 用新 session 处理，避免事务状态混乱
                async with self.session_factory() as new_session:
                    # 用 for_update 确保原子性：只有状态为 pending 时才处理
                    task = await new_session.scalar(
                        select(DailyTask)
                        .where(DailyTask.task_date == summary.task_date)
                        .with_for_update()
                    )
                    if task and task.status == "pending":
                        await self._trigger_past_date_completion(new_session, summary.task_date)
                        return FileIngestResult(
                            status="imported_and_processed",
                            source_path=str(path),
                            filename=summary.filename,
                            file_id=summary.file_id,
                            task_date=str(summary.task_date),
                            batch_count=summary.batch_count,
                        )

            await session.commit()
            return FileIngestResult(
                status="imported",
                source_path=str(path),
                filename=summary.filename,
                file_id=summary.file_id,
                task_date=str(summary.task_date),
                batch_count=summary.batch_count,
            )

    async def _trigger_past_date_completion(self, session: AsyncSession, task_date) -> None:
        """过期日期文件导入后，立即处理批次并触发日终分析。"""
        from app.services.factory import build_pipeline

        logger = get_logger(__name__)
        logger.info(f"[{task_date}] 过期日期，立即触发批次处理和日终分析")

        # 先标记任务状态，防止重复处理
        task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task:
            task.status = "running"
            await session.commit()

        # 刷新 session，确保所有对象状态最新
        session.expire_all()

        pipeline = await build_pipeline(self._scene_mode or "caller_llm", session)
        await pipeline.start_task(task_date)

        # 处理所有 pending 批次
        while True:
            batch = await session.scalar(
                select(ImportBatch)
                .where(ImportBatch.task_date == task_date, ImportBatch.status == "pending")
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if batch is None:
                break
            batch.status = "processing"
            batch.locked_at = datetime.now()
            await session.commit()

            rows = await session.scalars(
                select(RawSMSRecord)
                .where(RawSMSRecord.batch_id == batch.id, RawSMSRecord.status == "pending")
                .order_by(RawSMSRecord.row_no)
            )
            raw_rows = rows.all()
            if not raw_rows:
                batch.status = "done"
                await session.commit()
                continue

            # 检查哪些 raw_record_id 已经处理过（避免重复插入）
            existing_raw_ids = {
                row.raw_record_id
                for row in (
                    await session.scalars(
                        select(SMSRecord.raw_record_id).where(
                            SMSRecord.raw_record_id.in_([r.id for r in raw_rows])
                        )
                    )
                ).all()
                if row.raw_record_id is not None
            }
            new_rows = [r for r in raw_rows if r.id not in existing_raw_ids]
            if not new_rows:
                batch.status = "done"
                await session.commit()
                continue

            from app.schemas import RawSMS
            try:
                sms_rows = [
                    RawSMS(caller=r.caller, callee=r.callee, content=r.content,
                           receive_time=r.receive_time, raw_record_id=r.id, batch_id=batch.id)
                    for r in new_rows
                ]
                await pipeline.process_batch(sms_rows, task_date, commit=True)
                for r in new_rows:
                    r.status = "processed"
                batch.status = "done"
                batch.processed_at = datetime.now()
                await session.commit()
                logger.info(f"[{task_date}] 过期日期批次 {batch.id} 处理完成 (skip {len(raw_rows) - len(new_rows)} duplicates)")
            except Exception as e:
                batch.status = "failed"
                batch.error_message = str(e)[:500]
                await session.commit()
                logger.error(f"[{task_date}] 过期日期批次 {batch.id} 失败: {e}")
                raise

        # 触发日终分析
        logger.info(f"[{task_date}] 过期日期批次处理完成，执行日终分析")
        await pipeline.finish_task(task_date)
        task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task:
            task.input_status = "closed"
            task.nearline_status = "done"
            task.status = "finished"
            task.finished_at = datetime.now()
            await session.commit()
        logger.info(f"[{task_date}] 过期日期日终分析完成")

    async def run_once(self) -> FileIngestResult | None:
        candidates = self._candidate_files()
        if not candidates:
            return None

        original = candidates[0]
        claimed = self.claim_file(original)
        try:
            result = await self.import_claimed_file(claimed)
            claimed.unlink(missing_ok=True)
            return result
        except Exception as exc:
            failed = self._unique_target(self.failed_dir, claimed.name)
            if claimed.exists():
                claimed.replace(failed)
            return FileIngestResult(
                status="failed",
                source_path=str(failed),
                filename=failed.name,
                error=str(exc),
            )

    async def run_until_drained(self) -> list[FileIngestResult]:
        results = []
        while True:
            result = await self.run_once()
            if result is None:
                return results
            results.append(result)

    async def run_forever(self) -> None:
        while True:
            await self.run_once()
            await asyncio.sleep(self.poll_interval)
