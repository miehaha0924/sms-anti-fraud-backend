from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models import (
    Base,
    Blacklist,
    CallerResult,
    ImportBatch,
    LLMCallLog,
    SMSRecord,
)
from app.schemas import RawSMS
from app.services.batch_consumer import BatchConsumer
from app.services.factory import build_pipeline
from app.services.importer.csv_importer import import_csv_file
from app.services.workers import NearlineWorker


def _write_csv(path: Path, rows: list[str]) -> None:
    path.write_text("\n".join(["时间,主叫号码,被叫号码,短信内容", *rows]), encoding="utf-8")


async def _session_factory():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, Session


class _CountingFakeLLM:
    """记录调用次数的假 LLM，签名兼容 LLMClient.complete 的新增 kwargs，并实现 drain 接口。"""

    def __init__(self):
        self.call_count = 0
        self._records: list = []

    async def complete(self, prompt: str, *, max_tokens=None, attempts=3, scope="sms_judge", caller=None, content_hash=None, task_date=None, batch_id=None, **kwargs) -> dict:
        self.call_count += 1
        from app.core.llm_client import LLMCallRecord

        self._records.append(
            LLMCallRecord(
                scope=scope,
                prompt_chars=len(prompt or ""),
                response_chars=2,
                prompt_tokens=None,
                completion_tokens=None,
                total_tokens=None,
                elapsed_ms=1,
                attempt=1,
                status="success",
                method=scope,
                model="fake",
                caller=caller,
                content_hash=content_hash,
                error=None,
                prompt_excerpt=prompt[:80],
                response_excerpt='{"label":"spam"}',
                task_date=task_date,
                batch_id=batch_id,
            )
        )
        if "号码画像" in prompt or "当日行为" in prompt or "代表短信" in prompt:
            return {"label": "spam_sender", "category": "骚扰催收", "confidence": 0.92, "reason": "fake"}
        return {"label": "spam", "category": "利益诱导", "confidence": 0.9, "reason": "fake"}

    def drain_call_records(self):
        records, self._records = self._records, []
        return records


async def test_batch_records_processing_elapsed_ms(tmp_path):
    engine, Session = await _session_factory()
    try:
        csv_path = tmp_path / "batch_timing.csv"
        _write_csv(csv_path, ["2026-06-01T09:00:00,13800000001,13900000001,普通通知"])
        from app.services.workers import FileIngestWorker

        await FileIngestWorker(tmp_path, session_factory=Session, stable_seconds=0).run_once()

        async with Session() as session:
            pipeline = await build_pipeline("rule_only", session)
            consumer = BatchConsumer(session, pipeline)
            result = await consumer.process_one_batch(date(2026, 6, 1))
            assert result is not None
            batch = await session.get(ImportBatch, result.batch_id)
            assert batch is not None
            assert batch.processing_elapsed_ms is not None
            assert batch.processing_elapsed_ms >= 0
    finally:
        await engine.dispose()


async def test_url_blacklist_matches_normalized_obfuscated_variant():
    engine, Session = await _session_factory()
    try:
        async with Session() as session:
            session.add(Blacklist(item_type="url", item_value="http://127.0.0.1/a", source="test"))
            await session.commit()
            pipeline = await build_pipeline("rule_only", session)
            await pipeline.process_batch(
                [
                    RawSMS(
                        "13800000001",
                        None,
                        "入口 hTtP://2130706433/a",
                        datetime(2026, 7, 6, 13, 40),
                    )
                ],
                date(2026, 7, 6),
            )
            record = await session.scalar(select(SMSRecord))

            assert record is not None
            assert record.url_in_blacklist is True
            assert record.url_is_obfuscated is True
            assert record.url_or_domain_host == "127.0.0.1"
            assert "http://127.0.0.1/a" in record.url_or_domain_variants
            assert record.sms_label == "spam"
    finally:
        await engine.dispose()


async def test_llm_call_logs_persisted_after_batch(tmp_path):
    engine, Session = await _session_factory()
    try:
        csv_path = tmp_path / "llm_log.csv"
        _write_csv(
            csv_path,
            [
                "2026-06-01T09:00:00,13800000001,13900000001,兼职返利先垫付后高额返利",
                "2026-06-01T09:00:10,13800000002,13900000002,普通见面提醒",
            ],
        )
        from app.services.workers import FileIngestWorker

        await FileIngestWorker(tmp_path, session_factory=Session, stable_seconds=0).run_once()

        worker = NearlineWorker("full_llm", session_factory=Session)
        # 注入假 LLM：通过 build_pipeline 自定义 client 不便，这里直接构造后替换
        async with Session() as session:
            fake_llm = _CountingFakeLLM()
            pipeline = await build_pipeline("full_llm", session, llm_client=fake_llm)
            consumer = BatchConsumer(session, pipeline)
            await consumer.process_one_batch(date(2026, 6, 1))
            # 手动触发 NearlineWorker 的落库逻辑（复用其静态方法）
            await NearlineWorker._persist_llm_logs(session, pipeline, batch_id=1, task_date=date(2026, 6, 1))

            count = await session.scalar(select(func.count()).select_from(LLMCallLog))
            assert count is not None and count >= 2
            rows = (
                await session.scalars(select(LLMCallLog).order_by(LLMCallLog.id))
            ).all()
            assert all(r.status == "success" for r in rows)
            assert all(r.elapsed_ms is not None and r.elapsed_ms >= 0 for r in rows)
            assert any(r.scope == "sms_judge" for r in rows)
    finally:
        await engine.dispose()


async def test_intermediate_caller_result_created_at_threshold(tmp_path):
    engine, Session = await _session_factory()
    try:
        # 单个主叫 10 条不同内容 -> 达到默认阈值 10；全部放在同一 5 分钟窗口内确保一个批次
        rows = []
        for i in range(10):
            rows.append(f"2026-06-01T09:00:{i:02d},13800000001,1390000000{i % 5},内容编号{i}兼职返利")
        csv_path = tmp_path / "threshold.csv"
        _write_csv(csv_path, rows)
        from app.services.workers import FileIngestWorker

        await FileIngestWorker(tmp_path, session_factory=Session, stable_seconds=0).run_once()

        async with Session() as session:
            fake_llm = _CountingFakeLLM()
            pipeline = await build_pipeline("caller_llm", session, llm_client=fake_llm)
            consumer = BatchConsumer(session, pipeline)
            await consumer.process_one_batch(date(2026, 6, 1))

            intermediate = (
                await session.scalars(
                    select(CallerResult).where(
                        CallerResult.task_date == date(2026, 6, 1),
                        CallerResult.caller == "13800000001",
                        CallerResult.is_intermediate.is_(True),
                    )
                )
            ).all()
            assert len(intermediate) == 1
            assert intermediate[0].judged_sms_total == 10
            assert intermediate[0].label == "spam_sender"

            # 日终最终结果
            await pipeline.finish_task(date(2026, 6, 1))
            final = (
                await session.scalars(
                    select(CallerResult).where(
                        CallerResult.task_date == date(2026, 6, 1),
                        CallerResult.caller == "13800000001",
                        CallerResult.is_intermediate.is_(False),
                    )
                )
            ).all()
            assert len(final) == 1
            assert final[0].judged_sms_total == 10
            # 中间结果仍保留
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(CallerResult)
                    .where(
                        CallerResult.task_date == date(2026, 6, 1),
                        CallerResult.is_intermediate.is_(True),
                    )
                )
            ) == 1
    finally:
        await engine.dispose()


async def test_intermediate_result_refreshed_on_higher_volume(tmp_path):
    engine, Session = await _session_factory()
    try:
        async with Session() as session:
            fake_llm = _CountingFakeLLM()
            pipeline = await build_pipeline("caller_llm", session, llm_client=fake_llm)
            task_date = date(2026, 6, 1)
            # 第一批：5 条，未达阈值
            rows1 = [
                RawSMS(
                    caller="13800000001",
                    callee="13900000001",
                    content=f"内容{i}兼职返利",
                    receive_time=datetime(2026, 6, 1, 9, i),
                    raw_record_id=1000 + i,
                    batch_id=1,
                )
                for i in range(5)
            ]
            await pipeline.process_batch(rows1, task_date)
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(CallerResult)
                    .where(CallerResult.is_intermediate.is_(True))
                )
            ) == 0

            # 第二批：再 5 条，累计 10 -> 触发中间研判
            rows2 = [
                RawSMS(
                    caller="13800000001",
                    callee="13900000001",
                    content=f"第二批内容{i}兼职返利",
                    receive_time=datetime(2026, 6, 1, 10, i),
                    raw_record_id=2000 + i,
                    batch_id=2,
                )
                for i in range(5)
            ]
            await pipeline.process_batch(rows2, task_date)
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(CallerResult)
                    .where(CallerResult.is_intermediate.is_(True))
                )
            ) == 1
    finally:
        await engine.dispose()
