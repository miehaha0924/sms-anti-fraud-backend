from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime
from typing import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import SessionLocal
from app.models import DailyTask
from app.services.day_end import run_day_end_analysis
from app.core.logging_config import get_logger

logger = get_logger(__name__)


AnalysisRunner = Callable[[AsyncSession, date], Awaitable[dict]]


@dataclass(slots=True)
class DayEndRunResult:
    task_date: str | None = None
    status: str = "skipped"
    summary: dict | None = None
    error: str | None = None


class DayEndWorker:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] = SessionLocal,
        poll_interval: float = 30,
        analysis_runner: AnalysisRunner = run_day_end_analysis,
    ):
        self.session_factory = session_factory
        self.poll_interval = poll_interval
        self.analysis_runner = analysis_runner

    async def claim_ready_task(self, session: AsyncSession, task_date: date | None = None) -> date | None:
        # 查询条件：input已关闭，近线已完成，日终待处理
        statement = select(DailyTask).where(
            DailyTask.input_status == "closed",
            DailyTask.nearline_status == "done",
            DailyTask.day_end_status == "pending",
        )
        if task_date is not None:
            statement = statement.where(DailyTask.task_date == task_date)
        task = await session.scalar(statement.order_by(DailyTask.task_date).limit(1).with_for_update(skip_locked=True))
        if task is None:
            await session.commit()
            return None
        # 更新状态为处理中
        task.day_end_status = "processing"
        task.day_end_locked_at = datetime.now()
        await session.commit()
        logger.info(f"[{task.task_date}] DayEndWorker 已接管任务，状态: processing")
        return task.task_date

    async def run_once(self, task_date: date | None = None) -> DayEndRunResult:
        async with self.session_factory() as session:
            claimed_date = await self.claim_ready_task(session, task_date)
            if claimed_date is None:
                return DayEndRunResult()
            started_at = datetime.now()
            logger.info(f"[{claimed_date}] 开始执行日终分析...")
            try:
                summary = await self.analysis_runner(session, claimed_date)
                logger.info(f"[{claimed_date}] 日终分析执行完成")
            except Exception as exc:
                await session.rollback()
                logger.error(f"[{claimed_date}] 日终分析执行失败: {exc}")
                task = await session.scalar(select(DailyTask).where(DailyTask.task_date == claimed_date))
                if task is not None:
                    task.day_end_status = "failed"
                    task.day_end_error = str(exc)[:2000]
                    await session.commit()
                return DayEndRunResult(task_date=str(claimed_date), status="failed", error=str(exc))

            finished_at = datetime.now()
            elapsed_ms = int((finished_at - started_at).total_seconds() * 1000)
            task = await session.scalar(select(DailyTask).where(DailyTask.task_date == claimed_date))
            if task is not None:
                task.day_end_status = "done"
                task.day_end_error = None
                task.day_end_started_at = started_at
                task.day_end_finished_at = finished_at
                task.day_end_elapsed_ms = elapsed_ms
                await session.commit()
                logger.info(f"[{claimed_date}] 日终分析完成! 耗时: {elapsed_ms}ms")
            return DayEndRunResult(task_date=str(claimed_date), status="done", summary=summary)

    async def run_forever(self) -> None:
        while True:
            await self.run_once()
            await asyncio.sleep(self.poll_interval)
