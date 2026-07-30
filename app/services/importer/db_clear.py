from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    CallerResult,
    CallerExternalEvidence,
    Blacklist,
    BlacklistTraceback,
    CandidateRule,
    DailyTask,
    DayEndDiff,
    FraudCluster,
    ImportBatch,
    ImportFile,
    LLMCallLog,
    RawSMSRecord,
    SMSRecord,
)


async def clear_business_data(session: AsyncSession) -> dict[str, int]:
    """清空业务数据，保留规则种子（keyword_rule / combo_rule / blacklist）。"""
    counts = {
        "raw_sms_record": await session.scalar(select(func.count()).select_from(RawSMSRecord)) or 0,
        "import_batch": await session.scalar(select(func.count()).select_from(ImportBatch)) or 0,
        "import_file": await session.scalar(select(func.count()).select_from(ImportFile)) or 0,
        "sms_record": await session.scalar(select(func.count()).select_from(SMSRecord)) or 0,
        "caller_result": await session.scalar(select(func.count()).select_from(CallerResult)) or 0,
        "caller_external_evidence": await session.scalar(
            select(func.count()).select_from(CallerExternalEvidence)
        ) or 0,
        "daily_task": await session.scalar(select(func.count()).select_from(DailyTask)) or 0,
        "day_end_diff": await session.scalar(select(func.count()).select_from(DayEndDiff)) or 0,
        "candidate_rule": await session.scalar(select(func.count()).select_from(CandidateRule)) or 0,
        "fraud_cluster": await session.scalar(select(func.count()).select_from(FraudCluster)) or 0,
        "blacklist_traceback": await session.scalar(select(func.count()).select_from(BlacklistTraceback)) or 0,
        "llm_call_log": await session.scalar(select(func.count()).select_from(LLMCallLog)) or 0,
        "generated_blacklist": await session.scalar(
            select(func.count()).select_from(Blacklist).where(Blacklist.source == "day_end_consensus")
        ) or 0,
    }
    await session.execute(delete(BlacklistTraceback))
    await session.execute(delete(FraudCluster))
    await session.execute(delete(CandidateRule))
    await session.execute(delete(DayEndDiff))
    await session.execute(delete(LLMCallLog))
    await session.execute(delete(SMSRecord))
    await session.execute(delete(CallerExternalEvidence))
    await session.execute(delete(CallerResult))
    await session.execute(delete(RawSMSRecord))
    await session.execute(delete(ImportBatch))
    await session.execute(delete(ImportFile))
    await session.execute(delete(DailyTask))
    await session.execute(delete(Blacklist).where(Blacklist.source == "day_end_consensus"))
    await session.commit()
    return counts
