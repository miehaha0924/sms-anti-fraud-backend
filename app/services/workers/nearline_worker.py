from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import date, datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import SessionLocal
from app.models import CallerExternalEvidence, CallerResult, DailyTask, ImportBatch, SMSRecord, WorkerModeConfig
from app.services.batch_consumer import BatchProcessResult, BatchConsumer
from app.services.external_evidence_builder import build_external_evidence
from app.services.factory import build_pipeline, VALID_MODES
from app.services.pipeline import Pipeline
from config.settings import settings
from app.core.logging_config import get_logger

logger = get_logger(__name__)


@dataclass(slots=True)
class NearlineRunResult:
    processed_batches: int = 0
    caller_results: int = 0
    finished: bool = False


class NearlineWorker:
    def __init__(
        self,
        mode: str | None = None,
        *,
        session_factory: async_sessionmaker[AsyncSession] = SessionLocal,
        poll_interval: float = 3,
        intermediate_caller_threshold: int | None = None,
        final_caller_high_risk_threshold: int | None = None,
        enabled_fixed_rules: frozenset[str] | None = None,
        keyword_rule_ids: frozenset[int] | None = None,
        combo_rule_ids: frozenset[int] | None = None,
    ):
        if intermediate_caller_threshold is not None and intermediate_caller_threshold <= 0:
            raise ValueError("中间号码研判阈值必须大于 0")
        if final_caller_high_risk_threshold is not None and final_caller_high_risk_threshold <= 0:
            raise ValueError("日终高风险阈值必须大于 0")
        self.session_factory = session_factory
        self.poll_interval = poll_interval
        self.config = replace(
            settings,
            intermediate_caller_judge_threshold=(
                intermediate_caller_threshold
                if intermediate_caller_threshold is not None
                else settings.intermediate_caller_judge_threshold
            ),
            final_caller_high_risk_threshold=(
                final_caller_high_risk_threshold
                if final_caller_high_risk_threshold is not None
                else settings.final_caller_high_risk_threshold
            ),
        )
        self.enabled_fixed_rules = enabled_fixed_rules
        self.keyword_rule_ids = keyword_rule_ids
        self.combo_rule_ids = combo_rule_ids
        self._pipelines: dict[date, Pipeline] = {}
        self._mode = mode  # None = 从数据库实时读取
        logger.info(f"NearlineWorker初始化: mode={'DB实时读取' if mode is None else mode}, poll_interval={poll_interval}")

    async def _current_mode(self, session: AsyncSession) -> str:
        """从数据库实时读取当前 mode 配置。"""
        config = await session.scalar(select(WorkerModeConfig).limit(1))
        return config.mode if config else "caller_llm"

    async def _pipeline_for(self, session: AsyncSession, task_date: date) -> Pipeline:
        mode = self._mode or await self._current_mode(session)
        cached = self._pipelines.get(task_date)
        if cached is not None:
            if cached.scene_mode != mode:
                logger.info(f"[{task_date}] Mode 从 {cached.scene_mode} 变更为 {mode}，重建 Pipeline")
                self._pipelines.pop(task_date, None)
            else:
                return cached
        pipeline = await build_pipeline(
            mode,
            session,
            config=self.config,
            enabled_fixed_rules=self.enabled_fixed_rules,
            keyword_rule_ids=self.keyword_rule_ids,
            combo_rule_ids=self.combo_rule_ids,
        )
        self._pipelines[task_date] = pipeline
        logger.info(f"[{task_date}] Pipeline创建成功 (mode={mode})")
        return pipeline

    async def _next_pending_task_date(self, session: AsyncSession) -> date | None:
        return await session.scalar(
            select(ImportBatch.task_date)
            .where(ImportBatch.status == "pending")
            .order_by(ImportBatch.task_date, ImportBatch.daily_batch_no)
            .limit(1)
        )

    async def _next_closing_task_date(self, session: AsyncSession) -> date | None:
        return await session.scalar(
            select(DailyTask.task_date)
            .where(
                DailyTask.input_status == "closing",
                DailyTask.nearline_status != "done",
                DailyTask.close_after_batch_no.is_not(None),
            )
            .order_by(DailyTask.task_date)
            .limit(1)
        )

    async def _mark_running(self, session: AsyncSession, task_date: date) -> None:
        task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task is not None and task.nearline_status == "pending":
            task.nearline_status = "running"
            task.nearline_locked_at = datetime.now()
            await session.commit()

    async def _check_stop(self, session: AsyncSession, task_date: date) -> bool:
        task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task and task.stop_requested:
            logger.info(f"[{task_date}] 检测到停止请求，停止处理")

            # 重置所有卡在 processing 的批次（防止停止时刚好有批次被认领）
            await session.execute(
                update(ImportBatch)
                .where(
                    ImportBatch.task_date == task_date,
                    ImportBatch.status == "processing"
                )
                .values(status="pending", locked_at=None)
            )

            # 优先查询已最终化的结果，其次查中间结果
            caller_rows = (
                await session.scalars(
                    select(CallerResult).where(
                        CallerResult.task_date == task_date,
                        CallerResult.is_intermediate == False,
                    )
                )
            ).all()
            # 如果没有最终结果但有中间结果，立即生成最终结果
            if not caller_rows:
                caller_rows = (
                    await session.scalars(
                        select(CallerResult).where(
                            CallerResult.task_date == task_date,
                            CallerResult.is_intermediate == True,
                        )
                    )
                ).all()
                if caller_rows:
                    sms_counts = {}
                    sms_count_rows = await session.execute(
                        select(SMSRecord.caller, func.count(SMSRecord.id))
                        .where(SMSRecord.task_date == task_date)
                        .group_by(SMSRecord.caller)
                    )
                    for caller, cnt in sms_count_rows.all():
                        sms_counts[caller] = cnt
                    for row in caller_rows:
                        row.is_intermediate = False
                        row.judged_sms_total = sms_counts.get(row.caller, 0)
                    logger.info(f"[{task_date}] 停止时生成最终结果: {len(caller_rows)} 个号码")

            total_sms = await session.scalar(
                select(func.count(SMSRecord.id)).where(SMSRecord.task_date == task_date)
            ) or 0
            task.total_sms = total_sms
            task.total_callers = len(caller_rows)
            task.spam_callers = sum(1 for r in caller_rows if r.risk_level == "high")
            task.status = "finished"
            task.finished_at = datetime.now()
            task.nearline_status = "stopped"
            task.input_status = "closed"
            task.input_closed_at = datetime.now()
            task.stop_requested = False  # 重置标志，允许重新运行
            await session.commit()
            logger.info(f"[{task_date}] 任务已停止，保留 {len(caller_rows)} 个号码的已有结果")
            return True
        return False

    async def _process_one(self, session: AsyncSession, task_date: date) -> BatchProcessResult | None:
        pipeline = await self._pipeline_for(session, task_date)
        consumer = BatchConsumer(session, pipeline)
        result = await consumer.process_one_batch(task_date)
        if result is not None:
            await self._mark_running(session, task_date)
            await self._persist_llm_logs(session, pipeline, result.batch_id, task_date)
        return result

    @staticmethod
    async def _persist_llm_logs(session: AsyncSession, pipeline: Pipeline, batch_id: int | None, task_date: date) -> None:
        llm_client = pipeline.sms_judge.llm_client or pipeline.caller_judge.llm_client
        if llm_client is None:
            return
        records = llm_client.drain_call_records()
        if not records:
            return
        for record in records:
            if batch_id is not None and record.batch_id is None:
                record.batch_id = batch_id
            if record.task_date is None:
                record.task_date = task_date
        from app.services.llm_log_persister import records_to_rows

        session.add_all(records_to_rows(records))
        await session.commit()

    async def finish_if_ready(self, session: AsyncSession, task_date: date) -> int:
        logger.debug(f"[{task_date}] 检查是否可以完成任务")
        task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task is None:
            return 0

        # 检查停止标志（_check_stop 已设置 nearline_status="stopped"）
        if task.stop_requested or task.nearline_status == "stopped":
            logger.info(f"[{task_date}] 停止请求，跳过完成")
            return 0

        # 检查该日期所有批次的完成情况
        remaining = await session.scalar(
            select(func.count())
            .select_from(ImportBatch)
            .where(
                ImportBatch.task_date == task_date,
                ImportBatch.status != "done",
            )
        )

        # 正常关闸路径：input_status=closing 且 close_after_batch_no 之后的批次都已处理完
        if task.input_status == "closing" and task.close_after_batch_no is not None:
            remaining_in_window = await session.scalar(
                select(func.count())
                .select_from(ImportBatch)
                .where(
                    ImportBatch.task_date == task_date,
                    ImportBatch.daily_batch_no <= task.close_after_batch_no,
                    ImportBatch.status != "done",
                )
            )
            if remaining_in_window:
                return 0
        # 已过期日期的自动关闸：所有批次处理完毕即可完成
        elif task_date < date.today() and remaining == 0:
            logger.info(f"[{task_date}] 已过去日期，所有批次已处理完毕，自动关闸")
        else:
            return 0

        # 直接从数据库已有中间结果更新，不重建空 pipeline
        # 只查询还没有最终结果的中间行（跳过已被之前 finalize 的）
        existing_final_callers = {
            row.caller
            for row in (
                await session.scalars(
                    select(CallerResult.caller).where(
                        CallerResult.task_date == task_date,
                        CallerResult.is_intermediate == False,
                    )
                )
            ).all()
        }
        intermediate_rows = [
            row
            for row in (
                await session.scalars(
                    select(CallerResult).where(
                        CallerResult.task_date == task_date,
                        CallerResult.is_intermediate.is_(True),
                    )
                )
            ).all()
            if row.caller not in existing_final_callers
        ]

        if not intermediate_rows:
            logger.info(f"[{task_date}] 无待最终化的中间结果（全部已完成或无结果）")
            return 0

        # 从 SMSRecord 计算每个 caller 的累计短信数
        sms_counts = {}
        sms_count_rows = await session.execute(
            select(SMSRecord.caller, func.count(SMSRecord.id))
            .where(SMSRecord.task_date == task_date)
            .group_by(SMSRecord.caller)
        )
        for caller, cnt in sms_count_rows.all():
            sms_counts[caller] = cnt

        logger.info(f"[{task_date}] 从 {len(intermediate_rows)} 个中间结果生成最终结果")
        for row in intermediate_rows:
            row.is_intermediate = False
            row.judged_sms_total = sms_counts.get(row.caller, 0)

        # 写外部证据（内联 _upsert_external_evidence 逻辑）
        callers = [row.caller for row in intermediate_rows]
        existing_rows = {
            row.caller: row
            for row in (
                await session.scalars(
                    select(CallerExternalEvidence).where(
                        CallerExternalEvidence.task_date == task_date,
                        CallerExternalEvidence.is_intermediate.is_(False),
                        CallerExternalEvidence.caller.in_(callers),
                    )
                )
            ).all()
        }
        new_ext_rows: list[CallerExternalEvidence] = []
        for caller_row in intermediate_rows:
            payload = build_external_evidence(
                caller_row,
                intermediate_threshold=self.config.intermediate_caller_judge_threshold,
                final_high_risk_threshold=self.config.final_caller_high_risk_threshold,
            )
            existing = existing_rows.get(caller_row.caller)
            if existing is None:
                # 只提取 CallerExternalEvidence 模型支持的字段
                new_ext_rows.append(
                    CallerExternalEvidence(
                        task_date=task_date,
                        caller=caller_row.caller,
                        is_intermediate=False,
                        judged_sms_total=caller_row.judged_sms_total or 0,
                        risk_level=caller_row.risk_level or "medium",
                        category=caller_row.category,
                        confidence=caller_row.confidence,
                        method=caller_row.method,
                        evidence=payload,
                    )
                )
        if new_ext_rows:
            session.add_all(new_ext_rows)

        task.input_status = "closed"
        task.nearline_status = "done"
        task.nearline_error = None
        task.input_closed_at = datetime.now()
        task.total_sms = sum(sms_counts.values())
        task.total_callers = len(intermediate_rows)
        task.spam_callers = sum(1 for r in intermediate_rows if r.risk_level == "high")
        task.status = "finished"
        task.finished_at = datetime.now()
        await session.commit()
        logger.info(f"[{task_date}] 近线处理完成, {len(intermediate_rows)} 个号码, {task.spam_callers} 个涉诈")

        return len(intermediate_rows)

    async def run_once(self, task_date: date | None = None) -> NearlineRunResult:
        async with self.session_factory() as session:
            target_date = task_date or await self._next_pending_task_date(session)
            if target_date is None:
                target_date = await self._next_closing_task_date(session)
                if target_date is None:
                    logger.debug("无待处理任务")
                    return NearlineRunResult()
                # 检查停止标志
                if await self._check_stop(session, target_date):
                    return NearlineRunResult()
                caller_count = await self.finish_if_ready(session, target_date)
                return NearlineRunResult(caller_results=caller_count, finished=bool(caller_count))

            # 检查停止标志
            if await self._check_stop(session, target_date):
                return NearlineRunResult()

            logger.debug(f"[{target_date}] 开始处理批次")
            result = await self._process_one(session, target_date)
            caller_count = await self.finish_if_ready(session, target_date)
            return NearlineRunResult(
                processed_batches=1 if result is not None else 0,
                caller_results=caller_count,
                finished=bool(caller_count),
            )

    async def run_until_drained(self, task_date: date) -> NearlineRunResult:
        total = NearlineRunResult()
        while True:
            result = await self.run_once(task_date)
            total.processed_batches += result.processed_batches
            total.caller_results += result.caller_results
            total.finished = total.finished or result.finished
            if result.processed_batches == 0:
                logger.debug(f"数据耗尽: {total.processed_batches} 批次")
                return total

    async def run_until_done(self, task_date: date) -> NearlineRunResult:
        total = NearlineRunResult()
        while True:
            result = await self.run_once(task_date)
            total.processed_batches += result.processed_batches
            total.caller_results += result.caller_results
            total.finished = total.finished or result.finished
            if result.finished:
                return total
            if result.processed_batches == 0:
                logger.debug(f"数据耗尽: {total.processed_batches} 批次")
                return total

    async def run_forever(self) -> None:
        while True:
            await self.run_once()
            await asyncio.sleep(self.poll_interval)
