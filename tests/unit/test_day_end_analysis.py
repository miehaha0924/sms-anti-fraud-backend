from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models import Base, CallerResult, DailyTask, DayEndDiff
from app.services.day_end import run_day_end_analysis


class UnusedLLM:
    async def complete(self, *args, **kwargs):
        raise AssertionError("没有 rule_miss 时不应调用候选规则 LLM")


async def _session_factory():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def _caller_result(task_date: date, *, intermediate: bool = False) -> CallerResult:
    return CallerResult(
        task_date=task_date,
        caller="13800000001",
        label="normal_sender",
        category="正常",
        confidence=0.9,
        method="rule" if intermediate else "llm",
        reason="测试结果",
        profile={},
        evidence={},
        is_intermediate=intermediate,
    )


async def test_rule_only_does_not_persist_comparison_results():
    engine, Session = await _session_factory()
    task_date = date(2026, 6, 1)
    try:
        async with Session() as session:
            session.add(DailyTask(task_date=task_date, scene_mode="rule_only"))
            session.add(_caller_result(task_date))
            await session.commit()

            summary = await run_day_end_analysis(session, task_date)

            assert summary["comparison_enabled"] is False
            assert summary["diffs"] == 0
            assert await session.scalar(select(func.count()).select_from(DayEndDiff)) == 0
    finally:
        await engine.dispose()


async def test_caller_llm_persists_one_diff_for_final_result_only():
    engine, Session = await _session_factory()
    task_date = date(2026, 6, 2)
    try:
        async with Session() as session:
            session.add(DailyTask(task_date=task_date, scene_mode="caller_llm"))
            session.add_all([_caller_result(task_date), _caller_result(task_date, intermediate=True)])
            await session.commit()

            summary = await run_day_end_analysis(session, task_date, llm_client=UnusedLLM())

            assert summary["comparison_enabled"] is True
            assert summary["diffs"] == 1
            assert await session.scalar(select(func.count()).select_from(DayEndDiff)) == 1
    finally:
        await engine.dispose()
