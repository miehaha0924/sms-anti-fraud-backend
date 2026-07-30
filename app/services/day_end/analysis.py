from __future__ import annotations

from datetime import date

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_client import LLMClient
from app.models import BlacklistTraceback, CandidateRule, DailyTask, DayEndDiff, FraudCluster
from app.services.day_end.blacklist_traceback import BlacklistTracebackService
from app.services.day_end.diff_analyzer import DiffAnalyzer
from app.services.day_end.fraud_clusterer import FraudClusterer
from app.services.day_end.rule_candidate_generator import RuleCandidateGenerator
from app.services.day_end.rule_simulator import RuleSimulator
from config.settings import settings


async def _clear_day_end_outputs(session: AsyncSession, task_date: date) -> None:
    await session.execute(delete(BlacklistTraceback).where(BlacklistTraceback.task_date == task_date))
    await session.execute(delete(FraudCluster).where(FraudCluster.task_date == task_date))
    await session.execute(delete(CandidateRule).where(CandidateRule.task_date == task_date))
    await session.execute(delete(DayEndDiff).where(DayEndDiff.task_date == task_date))
    await session.flush()


async def run_day_end_analysis(session: AsyncSession, task_date: date, llm_client: LLMClient | None = None) -> dict:
    await _clear_day_end_outputs(session, task_date)

    scene_mode = await session.scalar(select(DailyTask.scene_mode).where(DailyTask.task_date == task_date))
    comparison_enabled = scene_mode in {"caller_llm", "full_llm"}
    diffs = []
    candidates = []
    rule_candidate_stats = {}
    if comparison_enabled:
        diffs = await DiffAnalyzer(session).analyze(task_date)
        await session.flush()

        client = llm_client or LLMClient(settings.llm)
        generator = RuleCandidateGenerator(session, client)
        candidates = await generator.generate(task_date, diffs)
        rule_candidate_stats = generator.last_run_stats
        await session.flush()
        await RuleSimulator(session).simulate(task_date, candidates)

    tracebacks = await BlacklistTracebackService(session).traceback(task_date)
    await session.flush()

    # 逻辑窝点是每日最后的独立研判，只写 fraud_cluster 供查询展示。
    # 它只读取已经完成的号码和短信结果，不回写号码风险、黑名单或处置状态。
    clusters = await FraudClusterer(session).cluster(task_date)
    cluster_judgments = {
        priority: sum(1 for row in clusters if (row.judgment or {}).get("priority") == priority)
        for priority in ("high", "medium", "low")
    }
    cluster_judgments["display_only"] = len(clusters)
    await session.commit()
    return {
        "task_date": str(task_date),
        "scene_mode": scene_mode,
        "comparison_enabled": comparison_enabled,
        "diffs": len(diffs),
        "candidate_rules": len(candidates),
        "clusters": len(clusters),
        "cluster_judgments": cluster_judgments,
        "blacklist_tracebacks": len(tracebacks),
        "rule_candidate_stats": rule_candidate_stats,
    }
