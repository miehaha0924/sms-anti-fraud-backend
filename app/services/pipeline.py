from __future__ import annotations

import asyncio
from datetime import date, datetime

from app.core.logging_config import get_logger
logger = get_logger(__name__)

INTERMEDIATE_CALLER_JUDGE_THRESHOLD = 10
FINAL_CALLER_HIGH_RISK_THRESHOLD = 10
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.entity_extractor import ExtractedEntities, extract_entities
from app.core.hasher import content_hash
from app.core.preprocessor import normalize_text
from app.models import CallerExternalEvidence, CallerResult, DailyTask, SMSRecord
from app.schemas import EvidenceCard, RawSMS
from app.services.caller_aggregator import CallerAggregator
from app.services.content_cache import ContentCache
from app.services.evidence_builder import EvidenceCardBuilder
from app.services.external_evidence_builder import build_external_evidence
from app.services.judging import CallerJudge, SMSJudge
from config.settings import caller_label_from_risk, caller_risk_from_label


INTERMEDIATE_CALLER_JUDGE_THRESHOLD = 10
FINAL_CALLER_HIGH_RISK_THRESHOLD = 10


class Pipeline:
    def __init__(
        self,
        evidence_builder: EvidenceCardBuilder,
        sms_judge: SMSJudge,
        caller_judge: CallerJudge,
        content_cache: ContentCache,
        caller_aggregator: CallerAggregator,
        session: AsyncSession | None,
        scene_mode: str,
        intermediate_threshold: int = INTERMEDIATE_CALLER_JUDGE_THRESHOLD,
        final_high_risk_threshold: int = FINAL_CALLER_HIGH_RISK_THRESHOLD,
    ):
        self.evidence_builder = evidence_builder
        self.matcher = evidence_builder.matcher
        self.sms_judge = sms_judge
        self.caller_judge = caller_judge
        self.cache = content_cache
        self.aggregator = caller_aggregator
        self.blacklist = evidence_builder.blacklist
        self.session = session
        self.scene_mode = scene_mode
        self.processed = 0
        self.intermediate_threshold = intermediate_threshold
        self.final_high_risk_threshold = final_high_risk_threshold
        self._intermediate_judged_callers: set[str] = set()

    async def start_task(self, task_date: date) -> bool:
        """启动任务，返回 True 表示需要继续处理批次"""
        logger.info(f"[{task_date}] 任务开始启动, 模式: {self.scene_mode}")
        if self.session is None:
            logger.error(f"[{task_date}] Session未初始化")
            return False
        existing = await self.session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if existing:
            # 允许重复执行，直接更新状态
            logger.info(f"[{task_date}] 任务已存在 ({existing.status})，重新启动处理")
            existing.status = 'running'
            existing.scene_mode = self.scene_mode
            await self.session.commit()
            return True  # 返回 True 表示需要处理批次
        self.session.add(DailyTask(task_date=task_date, scene_mode=self.scene_mode))
        await self.session.commit()
        logger.info(f"[{task_date}] 任务记录已创建, scene_mode={self.scene_mode}")
        return True  # 返回 True 表示需要处理批次

    @staticmethod
    def _sms_reason_code(evidence: EvidenceCard, result_method: str) -> str:
        if result_method == "cache":
            return "cache_reuse"
        if evidence.caller_in_blacklist or evidence.phone_in_blacklist or evidence.domain_in_blacklist or evidence.url_in_blacklist:
            return "blacklist_hit"
        if evidence.keyword_score:
            return "keyword_score_hit"
        if evidence.url_is_obfuscated:
            return "url_obfuscation"
        if evidence.has_url:
            return "url_signal"
        return "rule_no_hit"

    async def process_batch(self, rows: list[RawSMS], task_date: date, *, commit: bool = True) -> int:
        logger.info(f"[{task_date}] 处理批次: {len(rows)} 条短信")
        prepared: list[tuple[RawSMS, str | None, str, ExtractedEntities]] = []
        for row in rows:
            normalized = normalize_text(row.content)
            entities = extract_entities(row.content)
            hash_input = normalized
            if entities.url_is_obfuscated:
                hash_input = f"{normalized}\x1furl_obfuscation:{entities.url_obfuscation_type}"
            key = content_hash(hash_input)
            prepared.append((row, normalized, key, entities))
            self.cache.register_content(key, normalized, row.content)

        for _, _, key, _ in prepared:
            self.cache.increment(key)

        grouped: dict[str, list[tuple[RawSMS, EvidenceCard]]] = {}
        for row, normalized, key, entities in prepared:
            evidence = self.evidence_builder.build(row, normalized, key, entities)
            grouped.setdefault(key, []).append((row, evidence))

        self.evidence_builder.observe_batch(grouped)

        resolved = {}
        result_sources: dict[str, str] = {}
        missing: list[tuple[str, EvidenceCard]] = []
        for key, items in grouped.items():
            result = self.cache.get(key)
            if result is None:
                missing.append((key, items[0][1]))
            else:
                resolved[key] = result
                result_sources[key] = "cache"
        if missing:
            judgments = await asyncio.gather(
                *(self.sms_judge.judge(evidence, task_date=task_date) for _, evidence in missing),
                return_exceptions=True,
            )
            failures = []
            for (key, _), result in zip(missing, judgments):
                if isinstance(result, BaseException):
                    failures.append((key, result))
                else:
                    self.cache.put(key, result)
                    resolved[key] = result
                    result_sources[key] = result.sms_method
            if failures:
                raise RuntimeError(f"{len(failures)} 个唯一内容未获得 LLM 结果: {[key for key, _ in failures]}") from failures[0][1]

        records: list[SMSRecord] = []
        processed_at = datetime.now()
        callers_touched: set[str] = set()
        for key, items in grouped.items():
            result = resolved[key]
            for index, (row, evidence) in enumerate(items):
                result_method = "cache" if result_sources.get(key) == "cache" or index else result.sms_method
                if index:
                    self.cache.get(key)
                self.aggregator.update(row.caller, key, evidence, result, row.receive_time, row.callee)
                callers_touched.add(row.caller)
                records.append(
                    SMSRecord(
                        raw_record_id=row.raw_record_id,
                        batch_id=row.batch_id,
                        task_date=task_date,
                        caller=row.caller,
                        callee=row.callee,
                        content=row.content,
                        receive_time=row.receive_time,
                        content_hash=key,
                        sms_label=result.sms_label,
                        sms_category=result.sms_category,
                        processed_at=processed_at,
                        sms_method=result_method,
                        sms_reason_code=self._sms_reason_code(evidence, result_method),
                        url_or_domain=evidence.url_or_domain,
                        url_or_domain_host=evidence.url_or_domain_host,
                        url_or_domain_variants=evidence.url_or_domain_variants,
                        url_is_obfuscated=evidence.url_is_obfuscated,
                        url_obfuscation_type=evidence.url_obfuscation_type,
                        url_in_blacklist=evidence.url_in_blacklist,
                        callee_province=evidence.callee_province,
                        callee_city=evidence.callee_city,
                        callee_carrier=evidence.callee_carrier,
                        callee_number_type=evidence.callee_number_type,
                    )
                )
        if self.session is not None:
            self.session.add_all(records)
            if commit:
                await self.session.commit()
        self.processed += len(rows)

        logger.info(f"[{task_date}] 批次处理完成: {len(rows)} 条短信, 涉及 {len(callers_touched)} 个号码")
        await self._maybe_intermediate_judge(callers_touched, task_date)
        return len(rows)

    async def _maybe_intermediate_judge(self, callers: set[str], task_date: date) -> None:
        """对当天累计发送量达到阈值的主称作一次中间号码研判并落库（upsert）。"""
        if self.session is None or self.intermediate_threshold <= 0:
            return
        eligible = [
            caller
            for caller in callers
            if caller not in self._intermediate_judged_callers
            and self.aggregator.sms_total(caller) >= self.intermediate_threshold
        ]
        if not eligible:
            return
        logger.info(f"[{task_date}] 触发中间号码研判: {len(eligible)} 个号码达到阈值({self.intermediate_threshold})")
        rows = await self._upsert_intermediate_caller_results(task_date, eligible)
        self._intermediate_judged_callers.update(eligible)
        # 已中间研判过的号码在后续累计更高时也可再次刷新：从已研判集合移除已处理的，
        # 下次达到（更高）累计量时仍可重新研判。这里保留一次刷新，不反复触发。
        _ = rows

    async def _upsert_intermediate_caller_results(self, task_date: date, callers: list[str]) -> list[CallerResult]:
        results = await self.judge_callers(task_date, callers, scope="caller_intermediate")
        existing_rows = {
            row.caller: row
            for row in (
                await self.session.scalars(
                    select(CallerResult).where(
                        CallerResult.task_date == task_date,
                        CallerResult.is_intermediate.is_(True),
                        CallerResult.caller.in_(callers),
                    )
                )
            ).all()
        }
        new_rows: list[CallerResult] = []
        for caller_row in results:
            caller = caller_row.caller
            caller_row.is_intermediate = True
            caller_row.judged_sms_total = self.aggregator.sms_total(caller)
            existing = existing_rows.get(caller)
            if existing is not None:
                existing.label = caller_row.label
                existing.risk_level = caller_row.risk_level
                existing.category = caller_row.category
                existing.confidence = caller_row.confidence
                existing.method = caller_row.method
                existing.reason = caller_row.reason
                existing.profile = caller_row.profile
                existing.evidence = caller_row.evidence
                existing.judged_sms_total = self.aggregator.sms_total(caller)
            else:
                # 避免重复挂载：新建时清理可能的旧副本再添加
                new_rows.append(caller_row)
        if new_rows:
            self.session.add_all(new_rows)
        await self._upsert_external_evidence(task_date, results, is_intermediate=True)
        await self.session.commit()
        logger.info(f"[{task_date}] 中间号码研判完成: {len(results)} 个号码")
        return results

    async def _upsert_external_evidence(
        self,
        task_date: date,
        caller_rows: list[CallerResult],
        *,
        is_intermediate: bool,
    ) -> None:
        callers = [row.caller for row in caller_rows]
        if not callers:
            return
        existing_rows = {
            row.caller: row
            for row in (
                await self.session.scalars(
                    select(CallerExternalEvidence).where(
                        CallerExternalEvidence.task_date == task_date,
                        CallerExternalEvidence.is_intermediate.is_(is_intermediate),
                        CallerExternalEvidence.caller.in_(callers),
                    )
                )
            ).all()
        }
        new_rows: list[CallerExternalEvidence] = []
        for caller_row in caller_rows:
            payload = build_external_evidence(
                caller_row,
                intermediate_threshold=self.intermediate_threshold,
                final_high_risk_threshold=self.final_high_risk_threshold,
            )
            existing = existing_rows.get(caller_row.caller)
            if existing is None:
                new_rows.append(
                    CallerExternalEvidence(
                        task_date=task_date,
                        caller=caller_row.caller,
                        is_intermediate=is_intermediate,
                        judged_sms_total=caller_row.judged_sms_total or 0,
                        risk_level=caller_row.risk_level or "medium",
                        category=caller_row.category,
                        confidence=caller_row.confidence,
                        method=caller_row.method,
                        evidence=payload,
                    )
                )
                continue
            existing.judged_sms_total = caller_row.judged_sms_total or 0
            existing.risk_level = caller_row.risk_level or "medium"
            existing.category = caller_row.category
            existing.confidence = caller_row.confidence
            existing.method = caller_row.method
            existing.evidence = payload
        if new_rows:
            self.session.add_all(new_rows)

    async def judge_callers(
        self,
        task_date: date,
        callers: list[str],
        *,
        scope: str = "caller_judge",
        batch_id: int | None = None,
        high_risk_min_sms: int | None = None,
    ) -> list[CallerResult]:
        logger.info(f"[{task_date}] 号码研判开始: {len(callers)} 个号码, scope={scope}")
        async def judge_one(caller: str) -> CallerResult:
            profile = self.aggregator.get_profile(caller)
            evidence = self.aggregator.get_evidence(caller)
            self.evidence_builder.enrich_caller(profile, evidence)
            top_contents = evidence["top_similar_contents"]
            result = await self.caller_judge.judge(
                caller,
                profile,
                top_contents,
                task_date=task_date,
                batch_id=batch_id,
                scope=scope,
            )
            risk_level = result.risk_level or caller_risk_from_label(result.label)
            label = caller_label_from_risk(risk_level)
            reason = result.reason
            risk_cap_applied = False
            if high_risk_min_sms is not None and profile.get("sms_total", 0) < high_risk_min_sms and risk_level == "high":
                logger.info(f"[{task_date}] 号码 {caller} 风险封顶: high -> medium (短信量: {profile.get('sms_total', 0)})")
                risk_level = "medium"
                label = caller_label_from_risk(risk_level)
                reason = f"{reason}；短信量未达到日终高风险门槛{high_risk_min_sms}条，风险封顶为中风险"
                risk_cap_applied = True
            evidence["rule_or_llm_detail"] = {
                "reason": reason,
                "method": result.method,
                "risk_level": risk_level,
                "high_risk_min_sms": high_risk_min_sms,
                "risk_cap_applied": risk_cap_applied,
            }
            return CallerResult(
                task_date=task_date,
                caller=caller,
                label=label,
                risk_level=risk_level,
                category=result.category,
                confidence=result.confidence,
                method=result.method,
                reason=reason,
                profile=profile,
                evidence=evidence,
            )

        return await asyncio.gather(*(judge_one(caller) for caller in callers))

    async def finish_task(self, task_date: date) -> list[CallerResult]:
        logger.info(f"[{task_date}] 任务开始完成处理, 已处理 {self.processed} 条短信")
        caller_rows = await self.judge_callers(
            task_date,
            self.aggregator.all_callers(),
            high_risk_min_sms=self.final_high_risk_threshold,
        )
        if self.session is not None:
            # 覆盖/写入最终结果（is_intermediate=False）
            existing_final = {
                row.caller: row
                for row in (
                    await self.session.scalars(
                        select(CallerResult).where(
                            CallerResult.task_date == task_date,
                            CallerResult.is_intermediate.is_(False),
                        )
                    )
                ).all()
            }
            new_rows: list[CallerResult] = []
            for caller_row in caller_rows:
                caller_row.is_intermediate = False
                caller_row.judged_sms_total = self.aggregator.sms_total(caller_row.caller)
                existing = existing_final.get(caller_row.caller)
                if existing is not None:
                    existing.label = caller_row.label
                    existing.risk_level = caller_row.risk_level
                    existing.category = caller_row.category
                    existing.confidence = caller_row.confidence
                    existing.method = caller_row.method
                    existing.reason = caller_row.reason
                    existing.profile = caller_row.profile
                    existing.evidence = caller_row.evidence
                    existing.judged_sms_total = caller_row.judged_sms_total
                else:
                    new_rows.append(caller_row)
            if new_rows:
                self.session.add_all(new_rows)
            await self._upsert_external_evidence(task_date, caller_rows, is_intermediate=False)
            task = await self.session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
            if task is None:
                raise ValueError(f"{task_date} 的日任务不存在")
            # 注意：input_status, nearline_status 已在批次处理完成后设置，这里只更新号码研判相关字段
            task.status = "finished"
            task.nearline_error = None
            task.total_sms = self.processed
            task.total_callers = len(caller_rows)
            task.spam_callers = sum(row.risk_level == "high" for row in caller_rows)
            task.finished_at = datetime.now()
            await self.session.commit()
            logger.info(f"[{task_date}] 任务完成! 总计: {self.processed}条短信, {len(caller_rows)}个号码, {task.spam_callers}个高风险")
        return caller_rows

    def stats(self) -> dict:
        return {"processed": self.processed, "callers": len(self.aggregator.all_callers()), **self.cache.stats()}
