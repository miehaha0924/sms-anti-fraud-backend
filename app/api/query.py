from __future__ import annotations

import logging
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query

logger = logging.getLogger(__name__)
from sqlalchemy import Integer, case, func, select, over, desc
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.models import (
    BlacklistTraceback,
    CallerResult,
    CandidateRule,
    DailyTask,
    DayEndDiff,
    FraudCluster,
    ImportBatch,
    ImportFile,
    KeywordRule,
    LLMCallLog,
    RawSMSRecord,
    SMSRecord,
)
from app.services.day_end.rule_simulator import RuleSimulator
from app.core.auth import get_current_user, TokenData
from app.core.masker import DataMasker


router = APIRouter(prefix="/api", tags=["query"])


def _limit(value: int) -> int:
    return min(max(value, 1), 1000)


def _sms_payload(row: SMSRecord, raw: RawSMSRecord | None = None, masker: DataMasker | None = None) -> dict:
    payload = {
        "id": row.id,
        "task_date": row.task_date,
        "caller": row.caller,
        "callee": row.callee,
        "content": row.content,
        "receive_time": row.receive_time,
        "sms_label": row.sms_label,
        "sms_category": row.sms_category,
        "content_hash": row.content_hash,
        "raw_record_id": row.raw_record_id,
        "batch_id": row.batch_id,
        "processed_at": row.processed_at,
        "sms_method": row.sms_method,
        "sms_reason_code": row.sms_reason_code,
        "url_or_domain": row.url_or_domain,
        "url_or_domain_host": row.url_or_domain_host,
        "url_or_domain_variants": row.url_or_domain_variants,
        "url_is_obfuscated": row.url_is_obfuscated,
        "url_obfuscation_type": row.url_obfuscation_type,
        "url_in_blacklist": row.url_in_blacklist,
    }
    if masker:
        payload = masker.mask_sms_record(payload)
    if raw is not None:
        payload["raw_record"] = {
            "id": raw.id,
            "row_no": raw.row_no,
            "raw_payload": raw.raw_payload,
            "parse_error": raw.parse_error,
            "status": raw.status,
        }
    return payload


def _candidate_payload(row: CandidateRule) -> dict:
    return {
        "id": row.id,
        "task_date": row.task_date,
        "rule_type": row.rule_type,
        "rule_payload": row.rule_payload,
        "generated_by": row.generated_by,
        "source_diff_ids": row.source_diff_ids,
        "validation_status": row.validation_status,
        "simulation_result": row.simulation_result,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


@router.get("/tasks/{task_date}")
async def get_task(task_date: date, session: AsyncSession = Depends(get_session)):
    row = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
    if row is None:
        raise HTTPException(404, "任务不存在")
    return {
        "task_date": row.task_date,
        "status": row.status,
        "mode": row.scene_mode,
        "input_status": row.input_status,
        "nearline_status": row.nearline_status,
        "day_end_status": row.day_end_status,
        "last_receive_time": row.last_receive_time,
        "close_after_batch_no": row.close_after_batch_no,
        "input_close_reason": row.input_close_reason,
        "input_closed_at": row.input_closed_at,
        "nearline_locked_at": row.nearline_locked_at,
        "day_end_locked_at": row.day_end_locked_at,
        "nearline_error": row.nearline_error,
        "day_end_error": row.day_end_error,
        "day_end_started_at": row.day_end_started_at,
        "day_end_finished_at": row.day_end_finished_at,
        "day_end_elapsed_ms": row.day_end_elapsed_ms,
        "total_sms": row.total_sms,
        "total_callers": row.total_callers,
        "spam_callers": row.spam_callers,
        "started_at": row.started_at,
        "finished_at": row.finished_at,
    }


@router.get("/import/files")
async def get_import_files(
    status: str | None = None,
    limit: int = Query(100, ge=1),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    statement = select(ImportFile)
    if status:
        statement = statement.where(ImportFile.status == status)
    rows = (
        await session.scalars(
            statement.order_by(ImportFile.created_at.desc(), ImportFile.id.desc()).limit(_limit(limit)).offset(offset)
        )
    ).all()
    return [
        {
            "id": row.id,
            "task_date": row.task_date,
            "filename": row.filename,
            "source_path": row.source_path,
            "file_sha256": row.file_sha256,
            "encoding": row.encoding,
            "delimiter": row.delimiter,
            "status": row.status,
            "total_rows": row.total_rows,
            "valid_rows": row.valid_rows,
            "invalid_rows": row.invalid_rows,
            "error_summary": row.error_summary,
            "created_at": row.created_at,
            "imported_at": row.imported_at,
        }
        for row in rows
    ]


@router.get("/import/batches")
async def get_import_batches(
    task_date: date | None = None,
    status: str | None = None,
    limit: int = Query(100, ge=1),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    statement = select(ImportBatch)
    if task_date is not None:
        statement = statement.where(ImportBatch.task_date == task_date)
    if status:
        statement = statement.where(ImportBatch.status == status)
    rows = (
        await session.scalars(
            statement.order_by(ImportBatch.task_date, ImportBatch.daily_batch_no).limit(_limit(limit)).offset(offset)
        )
    ).all()
    return [
        {
            "id": row.id,
            "file_id": row.file_id,
            "task_date": row.task_date,
            "batch_no": row.batch_no,
            "daily_batch_no": row.daily_batch_no,
            "window_start": row.window_start,
            "window_end": row.window_end,
            "min_receive_time": row.min_receive_time,
            "max_receive_time": row.max_receive_time,
            "has_close_signal": row.has_close_signal,
            "row_count": row.row_count,
            "status": row.status,
            "locked_at": row.locked_at,
            "retry_count": row.retry_count,
            "error_message": row.error_message,
            "created_at": row.created_at,
            "processed_at": row.processed_at,
            "processing_elapsed_ms": row.processing_elapsed_ms,
        }
        for row in rows
    ]


@router.get("/import/batches/{batch_id}")
async def get_import_batch(
    batch_id: int,
    current_user: TokenData = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    masker = DataMasker(current_user.role)
    row = await session.get(ImportBatch, batch_id)
    if row is None:
        raise HTTPException(404, "批次不存在")
    raw_rows = (
        await session.scalars(select(RawSMSRecord).where(RawSMSRecord.batch_id == batch_id).order_by(RawSMSRecord.row_no).limit(100))
    ).all()
    masked_records = []
    for item in raw_rows:
        masked_records.append({
            "id": item.id,
            "row_no": item.row_no,
            "caller": masker.mask_phone(item.caller),
            "callee": masker.mask_phone(item.callee),
            "content": None if not current_user.role == "admin" else item.content,
            "receive_time": item.receive_time,
            "status": item.status,
            "parse_error": item.parse_error,
        })
    return {
        "id": row.id,
        "file_id": row.file_id,
        "task_date": row.task_date,
        "batch_no": row.batch_no,
        "daily_batch_no": row.daily_batch_no,
        "window_start": row.window_start,
        "window_end": row.window_end,
        "min_receive_time": row.min_receive_time,
        "max_receive_time": row.max_receive_time,
        "has_close_signal": row.has_close_signal,
        "row_count": row.row_count,
        "status": row.status,
        "locked_at": row.locked_at,
        "retry_count": row.retry_count,
        "error_message": row.error_message,
        "created_at": row.created_at,
        "processed_at": row.processed_at,
        "processing_elapsed_ms": row.processing_elapsed_ms,
        "raw_records": masked_records,
    }


@router.get("/callers")
async def get_callers(
    task_date: date,
    label: str | None = None,
    category: str | None = None,
    method: str | None = None,
    intermediate: bool | None = Query(None, description="None=全部，true=只看中间阈值研判，false=只看日终最终结果"),
    sort_by: str | None = Query(None, description="排序字段: risk, confidence, count"),
    sort_order: str | None = Query("desc", description="排序方向: asc, desc"),
    limit: int = Query(100, ge=1),
    offset: int = Query(0, ge=0),
    current_user: TokenData = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    logger.info(f"[get_callers] task_date={task_date}, sort_by={sort_by}, sort_order={sort_order}, limit={limit}, offset={offset}")
    masker = DataMasker(current_user.role)
    statement = select(CallerResult).where(CallerResult.task_date == task_date)
    if label:
        statement = statement.where(CallerResult.label == label)
    if category:
        statement = statement.where(CallerResult.category == category)
    if method:
        statement = statement.where(CallerResult.method == method)
    if intermediate is not None:
        statement = statement.where(CallerResult.is_intermediate.is_(intermediate))
    # else: intermediate=None 时查询所有记录

    # 排序：按选中的字段独立排序
    risk_order = case(
        (CallerResult.label == "spam_sender", 3),
        (CallerResult.label == "uncertain", 2),
        else_=1
    )

    if sort_by == "risk":
        # 按风险降序（高→中→低）
        statement = statement.order_by(
            risk_order.desc() if sort_order == "desc" else risk_order.asc(),
            CallerResult.id.desc()
        )
    elif sort_by == "confidence":
        # 按置信度降序
        statement = statement.order_by(
            CallerResult.confidence.desc() if sort_order == "desc" else CallerResult.confidence.asc(),
            CallerResult.id.desc()
        )
    elif sort_by == "count":
        # 按短信数降序
        statement = statement.order_by(
            CallerResult.judged_sms_total.desc() if sort_order == "desc" else CallerResult.judged_sms_total.asc(),
            CallerResult.id.desc()
        )
    else:
        # 默认按风险降序
        statement = statement.order_by(
            risk_order.desc(),
            CallerResult.id.desc()
        )

    # 获取总数
    count_statement = select(func.count()).select_from(statement.subquery())
    total = await session.scalar(count_statement) or 0

    # 获取各分类统计（不受分页影响）
    stats_statement = select(
        func.count().label("total"),
        func.sum((CallerResult.label == "spam_sender").cast(Integer)).label("high_risk"),
        func.sum((CallerResult.label == "uncertain").cast(Integer)).label("medium_risk"),
        func.sum((CallerResult.label == "normal_sender").cast(Integer)).label("low_risk"),
    ).where(CallerResult.task_date == task_date)
    if label:
        stats_statement = stats_statement.where(CallerResult.label == label)
    if category:
        stats_statement = stats_statement.where(CallerResult.category == category)
    if method:
        stats_statement = stats_statement.where(CallerResult.method == method)
    if intermediate is not None:
        stats_statement = stats_statement.where(CallerResult.is_intermediate.is_(intermediate))
    stats_row = (await session.execute(stats_statement)).one()

    rows = (await session.scalars(statement.limit(_limit(limit)).offset(offset))).all()
    # 调试日志：查看前5条的 label
    labels = [row.label for row in rows[:5]]
    logger.info(f"[get_callers] 返回数据 labels: {labels}")
    return {
        "total": total,
        "high_risk": stats_row.high_risk or 0,
        "medium_risk": stats_row.medium_risk or 0,
        "low_risk": stats_row.low_risk or 0,
        "items": [
            masker.mask_caller_result({
                "caller": row.caller,
                "label": row.label,
                "risk_level": row.risk_level,
                "category": row.category,
                "confidence": row.confidence,
                "method": row.method,
                "reason": row.reason,
                "is_intermediate": row.is_intermediate,
                "judged_sms_total": row.judged_sms_total,
                "processed_at": row.created_at,
                "profile": row.profile,
                "evidence": row.evidence,
            })
            for row in rows
        ]
    }


@router.get("/callers/{caller}/messages")
async def get_caller_messages(
    caller: str,
    task_date: date,
    limit: int = Query(100, ge=1),
    offset: int = Query(0, ge=0),
    current_user: TokenData = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    masker = DataMasker(current_user.role)
    rows = (
        await session.scalars(
            select(SMSRecord)
            .where(SMSRecord.task_date == task_date, SMSRecord.caller == caller)
            .order_by(SMSRecord.receive_time, SMSRecord.id)
            .limit(_limit(limit))
            .offset(offset)
        )
    ).all()
    raw_ids = [row.raw_record_id for row in rows if row.raw_record_id is not None]
    raw_rows = {}
    if raw_ids:
        raw_rows = {row.id: row for row in (await session.scalars(select(RawSMSRecord).where(RawSMSRecord.id.in_(raw_ids)))).all()}
    return [_sms_payload(row, raw_rows.get(row.raw_record_id), masker) for row in rows]


@router.get("/callers/{caller}")
async def get_caller(
    caller: str,
    task_date: date,
    intermediate: bool | None = Query(None, description="None=优先最终结果，true=只看中间阈值研判"),
    current_user: TokenData = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    masker = DataMasker(current_user.role)
    statement = select(CallerResult).where(CallerResult.task_date == task_date, CallerResult.caller == caller)
    if intermediate is not None:
        statement = statement.where(CallerResult.is_intermediate.is_(intermediate))
    else:
        statement = statement.order_by(CallerResult.is_intermediate.asc())
    row = await session.scalar(statement.limit(1))
    if row is None:
        raise HTTPException(404, "号码结果不存在")
    messages = (
        await session.scalars(
            select(SMSRecord)
            .where(SMSRecord.task_date == task_date, SMSRecord.caller == caller)
            .order_by(SMSRecord.receive_time, SMSRecord.id)
            .limit(20)
        )
    ).all()
    return {
        "task_date": row.task_date,
        "caller": masker.mask_phone(row.caller),
        "label": row.label,
        "risk_level": row.risk_level,
        "category": row.category,
        "confidence": row.confidence,
        "method": row.method,
        "reason": row.reason,
        "is_intermediate": row.is_intermediate,
        "judged_sms_total": row.judged_sms_total,
        "processed_at": row.created_at,
        "profile": row.profile,
        "evidence": row.evidence,
        "top_messages": [_sms_payload(item, None, masker) for item in messages],
    }


@router.get("/messages/{sms_id}")
async def get_message(
    sms_id: int,
    current_user: TokenData = Depends(get_current_user),
    session: AsyncSession = Depends(get_session)
):
    masker = DataMasker(current_user.role)
    row = await session.get(SMSRecord, sms_id)
    if row is None:
        raise HTTPException(404, "短信不存在")
    raw = await session.get(RawSMSRecord, row.raw_record_id) if row.raw_record_id is not None else None
    return _sms_payload(row, raw, masker)


@router.get("/day-end/diffs")
async def get_day_end_diffs(
    task_date: date,
    type: str | None = None,
    limit: int = Query(100, ge=1),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    statement = select(DayEndDiff).where(DayEndDiff.task_date == task_date)
    if type:
        statement = statement.where(DayEndDiff.diff_type == type)
    rows = (await session.scalars(statement.order_by(DayEndDiff.id).limit(_limit(limit)).offset(offset))).all()
    return [
        {
            "id": row.id,
            "task_date": row.task_date,
            "caller": row.caller,
            "rule_label": row.rule_label,
            "rule_category": row.rule_category,
            "rule_reason": row.rule_reason,
            "llm_label": row.llm_label,
            "llm_category": row.llm_category,
            "llm_confidence": row.llm_confidence,
            "llm_reason": row.llm_reason,
            "diff_type": row.diff_type,
            "miss_reason": row.miss_reason,
            "evidence_snapshot": row.evidence_snapshot,
        }
        for row in rows
    ]


@router.get("/day-end/candidate-rules")
async def get_candidate_rules(
    task_date: date,
    limit: int = Query(100, ge=1),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    rows = (
        await session.scalars(
            select(CandidateRule)
            .where(CandidateRule.task_date == task_date)
            .order_by(CandidateRule.id)
            .limit(_limit(limit))
            .offset(offset)
        )
    ).all()
    return [_candidate_payload(row) for row in rows]


@router.post("/day-end/candidate-rules/{candidate_id}/simulate")
async def simulate_candidate_rule(candidate_id: int, session: AsyncSession = Depends(get_session)):
    row = await session.get(CandidateRule, candidate_id)
    if row is None:
        raise HTTPException(404, "候选规则不存在")
    await RuleSimulator(session).simulate(row.task_date, [row])
    await session.commit()
    return _candidate_payload(row)


@router.post("/day-end/candidate-rules/{candidate_id}/approve")
async def approve_candidate_rule(candidate_id: int, session: AsyncSession = Depends(get_session)):
    row = await session.get(CandidateRule, candidate_id)
    if row is None:
        raise HTTPException(404, "候选规则不存在")
    if not (row.simulation_result or {}).get("accepted"):
        raise HTTPException(400, "候选规则未通过模拟，不能启用")
    if row.rule_type != "keyword":
        raise HTTPException(400, "仅支持启用 keyword 候选规则")
    payload = row.rule_payload or {}
    category = str(payload.get("category") or "")
    keyword = str(payload.get("keyword") or "")
    if not category or not keyword:
        raise HTTPException(400, "候选规则缺少 category 或 keyword")
    existing = await session.scalar(
        select(KeywordRule).where(KeywordRule.category == category, KeywordRule.keyword == keyword)
    )
    if existing is None:
        session.add(
            KeywordRule(
                category=category,
                keyword=keyword,
                weight=float(payload.get("weight", 1.0)),
                is_regex=bool(payload.get("is_regex", False)),
                enabled=True,
            )
        )
    else:
        existing.weight = float(payload.get("weight", existing.weight))
        existing.is_regex = bool(payload.get("is_regex", existing.is_regex))
        existing.enabled = True
    row.validation_status = "enabled"
    await session.commit()
    return _candidate_payload(row)


@router.get("/day-end/clusters")
async def get_fraud_clusters(
    task_date: date,
    limit: int = Query(100, ge=1),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    rows = (
        await session.scalars(
            select(FraudCluster)
            .where(FraudCluster.task_date == task_date)
            .order_by(FraudCluster.sms_count.desc(), FraudCluster.id)
            .limit(_limit(limit))
            .offset(offset)
        )
    ).all()
    return [
        {
            "id": row.id,
            "task_date": row.task_date,
            "cluster_key_type": row.cluster_key_type,
            "cluster_key_value": row.cluster_key_value,
            "caller_count": row.caller_count,
            "sms_count": row.sms_count,
            "representative_contents": row.representative_contents,
            "related_entities": row.related_entities,
            "risk_reason": row.risk_reason,
            "judgment": row.judgment,
            "action": row.action,
            "created_at": row.created_at,
        }
        for row in rows
    ]


@router.get("/day-end/blacklist-traceback")
async def get_blacklist_traceback(
    task_date: date,
    limit: int = Query(100, ge=1),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    rows = (
        await session.scalars(
            select(BlacklistTraceback)
            .where(BlacklistTraceback.task_date == task_date)
            .order_by(BlacklistTraceback.id)
            .limit(_limit(limit))
            .offset(offset)
        )
    ).all()
    return [
        {
            "id": row.id,
            "blacklist_id": row.blacklist_id,
            "task_date": row.task_date,
            "hit_type": row.hit_type,
            "hit_value": row.hit_value,
            "matched_sms_count": row.matched_sms_count,
            "matched_caller_count": row.matched_caller_count,
            "sample_sms_ids": row.sample_sms_ids,
            "action": row.action,
        }
        for row in rows
    ]


@router.get("/analysis-status")
async def get_analysis_status(
    task_date: date,
    session: AsyncSession = Depends(get_session),
):
    """调试端点：检查日终分析数据状态"""
    task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
    if task is None:
        raise HTTPException(404, "任务不存在")

    # 统计各表数据量
    caller_count = await session.scalar(
        select(func.count()).select_from(CallerResult).where(CallerResult.task_date == task_date)
    ) or 0
    diff_count = await session.scalar(
        select(func.count()).select_from(DayEndDiff).where(DayEndDiff.task_date == task_date)
    ) or 0
    cluster_count = await session.scalar(
        select(func.count()).select_from(FraudCluster).where(FraudCluster.task_date == task_date)
    ) or 0
    candidate_count = await session.scalar(
        select(func.count()).select_from(CandidateRule).where(CandidateRule.task_date == task_date)
    ) or 0
    traceback_count = await session.scalar(
        select(func.count()).select_from(BlacklistTraceback).where(BlacklistTraceback.task_date == task_date)
    ) or 0

    return {
        "task_date": str(task_date),
        "task_status": task.status,
        "day_end_status": task.day_end_status,
        "scene_mode": task.scene_mode,
        "counts": {
            "caller_results": caller_count,
            "day_end_diffs": diff_count,
            "fraud_clusters": cluster_count,
            "candidate_rules": candidate_count,
            "blacklist_tracebacks": traceback_count,
        }
    }


@router.get("/llm-call-logs")
async def get_llm_call_logs(
    task_date: date | None = None,
    scope: str | None = None,
    status: str | None = None,
    batch_id: int | None = None,
    limit: int = Query(100, ge=1),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    statement = select(LLMCallLog)
    if task_date is not None:
        statement = statement.where(LLMCallLog.task_date == task_date)
    if scope:
        statement = statement.where(LLMCallLog.scope == scope)
    if status:
        statement = statement.where(LLMCallLog.status == status)
    if batch_id is not None:
        statement = statement.where(LLMCallLog.batch_id == batch_id)
    rows = (
        await session.scalars(
            statement.order_by(LLMCallLog.id.desc()).limit(_limit(limit)).offset(offset)
        )
    ).all()
    return [
        {
            "id": row.id,
            "task_date": row.task_date,
            "batch_id": row.batch_id,
            "scope": row.scope,
            "caller": row.caller,
            "content_hash": row.content_hash,
            "model": row.model,
            "prompt_chars": row.prompt_chars,
            "response_chars": row.response_chars,
            "prompt_tokens": row.prompt_tokens,
            "completion_tokens": row.completion_tokens,
            "total_tokens": row.total_tokens,
            "elapsed_ms": row.elapsed_ms,
            "attempt": row.attempt,
            "status": row.status,
            "method": row.method,
            "error": row.error,
            "prompt_excerpt": row.prompt_excerpt,
            "response_excerpt": row.response_excerpt,
            "created_at": row.created_at,
        }
        for row in rows
    ]


@router.get("/llm-call-logs/summary")
async def get_llm_call_logs_summary(
    task_date: date | None = None,
    session: AsyncSession = Depends(get_session),
):
    statement = select(
        func.count().label("total"),
        func.sum((LLMCallLog.status == "success").cast(Integer)).label("success"),
        func.sum((LLMCallLog.status != "success").cast(Integer)).label("failed"),
        func.coalesce(func.sum(LLMCallLog.elapsed_ms), 0).label("total_elapsed_ms"),
        func.coalesce(func.sum(LLMCallLog.prompt_tokens), 0).label("total_prompt_tokens"),
        func.coalesce(func.sum(LLMCallLog.completion_tokens), 0).label("total_completion_tokens"),
        func.coalesce(func.sum(LLMCallLog.total_tokens), 0).label("total_tokens"),
    )
    if task_date is not None:
        statement = statement.where(LLMCallLog.task_date == task_date)
    row = (await session.execute(statement)).one()
    scope_statement = select(
        LLMCallLog.scope,
        func.count().label("calls"),
        func.sum((LLMCallLog.status == "success").cast(Integer)).label("success"),
        func.sum((LLMCallLog.status != "success").cast(Integer)).label("failed"),
        func.coalesce(func.sum(LLMCallLog.elapsed_ms), 0).label("elapsed_ms"),
    )
    if task_date is not None:
        scope_statement = scope_statement.where(LLMCallLog.task_date == task_date)
    scope_rows = (
        await session.execute(
            scope_statement.group_by(LLMCallLog.scope).order_by(LLMCallLog.scope)
        )
    ).all()
    return {
        "total": row.total or 0,
        "success": row.success or 0,
        "failed": row.failed or 0,
        "total_elapsed_ms": row.total_elapsed_ms or 0,
        "total_prompt_tokens": row.total_prompt_tokens or 0,
        "total_completion_tokens": row.total_completion_tokens or 0,
        "total_tokens": row.total_tokens or 0,
        "by_scope": [
            {
                "scope": scope_row.scope,
                "calls": scope_row.calls or 0,
                "success": scope_row.success or 0,
                "failed": scope_row.failed or 0,
                "elapsed_ms": scope_row.elapsed_ms or 0,
            }
            for scope_row in scope_rows
        ],
    }
