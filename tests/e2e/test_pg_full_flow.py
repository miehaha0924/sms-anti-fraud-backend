from __future__ import annotations

import asyncio
from datetime import date

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.database import get_session
from app.main import app
from app.models import Base, Blacklist, CandidateRule, FraudCluster, ImportBatch, RawSMSRecord, SMSRecord
from app.services.batch_consumer import BatchConsumer
from app.services.day_end import run_day_end_analysis
from app.services.factory import build_pipeline
from app.services.importer.csv_importer import import_csv_file


class FakeLLM:
    async def complete(self, prompt: str, *, max_tokens: int | None = None, attempts: int = 3, **kwargs) -> dict:
        return {"label": "spam_sender", "category": "骚扰催收", "confidence": 0.95, "reason": "测试高置信"}


class FakeRuleCandidateLLM:
    """日终候选规则场景使用的假 LLM：始终一次性返回合法的多词表达式候选规则。"""

    async def complete(self, prompt: str, *, max_tokens: int | None = None, attempts: int = 3, **kwargs) -> dict:
        return {
            "category": "骚扰催收",
            "keyword": "(本金|欠款)&(结清|减免)",
            "weight": 2.0,
            "reason": "催收话术组合命中",
        }


async def test_pg_import_consume_day_end_and_display_api(tmp_path):
    checkpoints: list[str] = []
    try:
        await asyncio.wait_for(_pg_import_consume_day_end_and_display_api(tmp_path, checkpoints), timeout=20)
    except TimeoutError as exc:
        last = checkpoints[-1] if checkpoints else "start"
        raise AssertionError(f"E2E flow timed out after checkpoint: {last}") from exc


async def _pg_import_consume_day_end_and_display_api(tmp_path, checkpoints: list[str]):
    task_date = date(2026, 6, 4)
    comma_csv = tmp_path / "comma.csv"
    comma_csv.write_text(
        "\n".join(
            [
                "时间,主叫号码,被叫号码,短信内容",
                "2026-06-04T09:00:01,13800000001,13910000001,本金结清请访问 http://bad.example.com/a 联系13900000000",
                "2026-06-04T09:06:01,13800000001,13910000002,本金结清请访问 http://bad.example.com/a 联系13900000000",
            ]
        ),
        encoding="utf-8",
    )
    semicolon_csv = tmp_path / "semicolon.csv"
    semicolon_csv.write_text(
        "\n".join(
            [
                "时间;主叫号码;被叫号码;短信内容",
                "2026-06-04T09:10:01;13800000002;13910000003;普通通知请查看 http://bad.example.com/a 联系13900000000",
                "2026-06-04T09:15:01;13800000003;13910000004;本金结清请访问 http://bad.example.com/a 联系13900000000",
            ]
        ),
        encoding="utf-8",
    )

    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        checkpoints.append("create_tables")
        await connection.run_sync(Base.metadata.create_all)

    async with Session() as session:
        checkpoints.append("import_comma")
        comma_summary = await import_csv_file(session, comma_csv, task_date)
        checkpoints.append("import_semicolon")
        semicolon_summary = await import_csv_file(session, semicolon_csv, task_date)
        assert comma_summary.valid_rows == 2
        assert semicolon_summary.valid_rows == 2
        assert await session.scalar(select(func.count()).select_from(SMSRecord)) == 0

        session.add(Blacklist(item_type="phone", item_value="13800000003", source="test"))
        await session.commit()

        checkpoints.append("build_pipeline")
        pipeline = await build_pipeline("caller_llm", session, llm_client=FakeLLM())
        consumer = BatchConsumer(session, pipeline)
        checkpoints.append("process_first")
        first = await consumer.process_one_batch(task_date)
        assert first is not None
        assert await session.scalar(select(func.count()).select_from(ImportBatch).where(ImportBatch.status == "done")) == 1

        checkpoints.append("process_loop")
        while await consumer.process_one_batch(task_date):
            pass
        checkpoints.append("finish_task")
        await pipeline.finish_task(task_date)

        raw_processed = await session.scalar(
            select(func.count()).select_from(RawSMSRecord).where(RawSMSRecord.status == "processed")
        )
        sms_count = await session.scalar(select(func.count()).select_from(SMSRecord))
        assert sms_count == raw_processed == 4
        assert await session.scalar(select(func.count()).select_from(ImportBatch).where(ImportBatch.status == "pending")) == 0

        checkpoints.append("day_end")
        summary = await run_day_end_analysis(session, task_date, llm_client=FakeRuleCandidateLLM())
        assert summary["diffs"] >= 1
        assert await session.scalar(select(func.count()).select_from(CandidateRule)) >= 1
        assert await session.scalar(select(func.count()).select_from(FraudCluster)) >= 3

    async def override_get_session():
        async with Session() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    try:
        checkpoints.append("api")
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            callers = (await client.get(f"/api/callers?task_date={task_date.isoformat()}")).json()
            assert callers and {"caller", "label", "processed_at"}.issubset(callers[0])

            detail = (await client.get(f"/api/callers/13800000001?task_date={task_date.isoformat()}")).json()
            assert detail["top_messages"][0]["batch_id"] is not None

            messages = (await client.get(f"/api/callers/13800000001/messages?task_date={task_date.isoformat()}")).json()
            assert messages[0]["raw_record"]["raw_payload"]

            rules = (await client.get(f"/api/day-end/candidate-rules?task_date={task_date.isoformat()}")).json()
            assert rules and {"rule_payload", "simulation_result", "validation_status"}.issubset(rules[0])

            clusters = (await client.get(f"/api/day-end/clusters?task_date={task_date.isoformat()}")).json()
            assert {item["cluster_key_type"] for item in clusters} >= {"domain", "content_phone", "template"}
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()
