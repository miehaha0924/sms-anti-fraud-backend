from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models import Base, CallerResult, DailyTask, ImportBatch, RawSMSRecord, SMSRecord
from app.services.workers import DayEndWorker, FileIngestWorker, NearlineWorker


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


async def test_file_ingest_worker_imports_stable_csv_deletes_file_and_marks_closing(tmp_path):
    engine, Session = await _session_factory()
    try:
        csv_path = tmp_path / "day_tail.csv"
        _write_csv(
            csv_path,
            [
                "2026-06-01T23:54:30,13800000001,13900000001,本金结清",
                "2026-06-01T23:55:10,13800000001,13900000002,本金结清",
            ],
        )

        worker = FileIngestWorker(tmp_path, session_factory=Session, stable_seconds=0)
        result = await worker.run_once()

        assert result is not None
        assert result.status == "imported"
        assert not csv_path.exists()
        async with Session() as session:
            task = await session.scalar(select(DailyTask).where(DailyTask.task_date == date(2026, 6, 1)))
            assert task is not None
            assert task.input_status == "closing"
            assert task.close_after_batch_no == 2
            assert task.last_receive_time.isoformat() == "2026-06-01T23:55:10"
            batches = (await session.scalars(select(ImportBatch).order_by(ImportBatch.daily_batch_no))).all()
            assert [batch.daily_batch_no for batch in batches] == [1, 2]
            assert [batch.has_close_signal for batch in batches] == [False, True]
            assert batches[0].min_receive_time.isoformat() == "2026-06-01T23:54:30"
            assert batches[1].max_receive_time.isoformat() == "2026-06-01T23:55:10"
            assert await session.scalar(select(func.count()).select_from(RawSMSRecord)) == 2
    finally:
        await engine.dispose()


async def test_file_ingest_worker_skips_unstable_file(tmp_path):
    engine, Session = await _session_factory()
    try:
        csv_path = tmp_path / "fresh.csv"
        _write_csv(csv_path, ["2026-06-01T09:00:00,13800000001,13900000001,普通通知"])
        os.utime(csv_path, None)

        worker = FileIngestWorker(tmp_path, session_factory=Session, stable_seconds=3600)
        assert await worker.run_once() is None
        assert csv_path.exists()
    finally:
        await engine.dispose()


async def test_file_ingest_worker_deletes_duplicate_without_creating_batches(tmp_path):
    engine, Session = await _session_factory()
    try:
        first = tmp_path / "first.csv"
        duplicate = tmp_path / "duplicate.csv"
        rows = ["2026-06-01T09:00:00,13800000001,13900000001,普通通知"]
        _write_csv(first, rows)
        worker = FileIngestWorker(tmp_path, session_factory=Session, stable_seconds=0)
        assert (await worker.run_once()).status == "imported"

        _write_csv(duplicate, rows)
        result = await worker.run_once()

        assert result is not None
        assert result.status == "duplicate"
        assert not duplicate.exists()
        async with Session() as session:
            assert await session.scalar(select(func.count()).select_from(ImportBatch)) == 1
            assert await session.scalar(select(func.count()).select_from(RawSMSRecord)) == 1
    finally:
        await engine.dispose()


async def test_nearline_worker_does_not_finish_open_input(tmp_path):
    engine, Session = await _session_factory()
    try:
        csv_path = tmp_path / "open.csv"
        _write_csv(csv_path, ["2026-06-01T09:00:00,13800000001,13900000001,本金结清"])
        await FileIngestWorker(tmp_path, session_factory=Session, stable_seconds=0).run_once()

        result = await NearlineWorker("rule_only", session_factory=Session).run_until_drained(date(2026, 6, 1))

        assert result.processed_batches == 1
        assert result.finished is False
        async with Session() as session:
            task = await session.scalar(select(DailyTask).where(DailyTask.task_date == date(2026, 6, 1)))
            assert task is not None
            assert task.input_status == "open"
            assert task.nearline_status == "running"
            assert await session.scalar(select(func.count()).select_from(SMSRecord)) == 1
            assert await session.scalar(select(func.count()).select_from(CallerResult)) == 0
    finally:
        await engine.dispose()


async def test_nearline_worker_finishes_after_close_boundary(tmp_path):
    engine, Session = await _session_factory()
    try:
        csv_path = tmp_path / "closing.csv"
        _write_csv(
            csv_path,
            [
                "2026-06-01T23:54:30,13800000001,13900000001,本金结清",
                "2026-06-01T23:55:10,13800000001,13900000002,本金结清",
            ],
        )
        await FileIngestWorker(tmp_path, session_factory=Session, stable_seconds=0).run_once()

        result = await NearlineWorker("rule_only", session_factory=Session).run_until_done(date(2026, 6, 1))

        assert result.processed_batches == 2
        assert result.finished is True
        async with Session() as session:
            task = await session.scalar(select(DailyTask).where(DailyTask.task_date == date(2026, 6, 1)))
            assert task is not None
            assert task.input_status == "closed"
            assert task.nearline_status == "done"
            assert await session.scalar(select(func.count()).select_from(CallerResult)) == 1
            assert await session.scalar(select(func.count()).select_from(ImportBatch).where(ImportBatch.status == "done")) == 2
    finally:
        await engine.dispose()


async def test_day_end_worker_only_processes_ready_task():
    engine, Session = await _session_factory()
    called = []

    async def fake_analysis(session, task_date):
        called.append(task_date)
        return {"task_date": str(task_date)}

    try:
        async with Session() as session:
            session.add_all(
                [
                    DailyTask(
                        task_date=date(2026, 6, 1),
                        scene_mode="rule_only",
                        input_status="closed",
                        nearline_status="done",
                        day_end_status="pending",
                    ),
                    DailyTask(
                        task_date=date(2026, 6, 2),
                        scene_mode="rule_only",
                        input_status="open",
                        nearline_status="pending",
                        day_end_status="pending",
                    ),
                ]
            )
            await session.commit()

        worker = DayEndWorker(session_factory=Session, analysis_runner=fake_analysis)
        skipped = await worker.run_once(date(2026, 6, 2))
        done = await worker.run_once(date(2026, 6, 1))

        assert skipped.status == "skipped"
        assert done.status == "done"
        assert called == [date(2026, 6, 1)]
        async with Session() as session:
            task = await session.scalar(select(DailyTask).where(DailyTask.task_date == date(2026, 6, 1)))
            assert task is not None
            assert task.day_end_status == "done"
    finally:
        await engine.dispose()
