from datetime import date

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models import Base, Blacklist, ImportBatch, ImportFile, RawSMSRecord, SMSRecord
from app.services.importer.db_clear import clear_business_data


async def test_clear_business_data_respects_import_foreign_keys():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Session = async_sessionmaker(engine, expire_on_commit=False)
    task_date = date(2026, 6, 1)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("PRAGMA foreign_keys=ON"))
            await connection.run_sync(Base.metadata.create_all)

        async with Session() as session:
            import_file = ImportFile(
                task_date=task_date,
                source_path="test.csv",
                filename="test.csv",
                file_sha256="a" * 64,
                encoding="utf-8",
                delimiter=",",
            )
            session.add(import_file)
            await session.flush()
            batch = ImportBatch(file_id=import_file.id, task_date=task_date, batch_no=1, daily_batch_no=1)
            session.add(batch)
            await session.flush()
            raw = RawSMSRecord(
                file_id=import_file.id,
                batch_id=batch.id,
                row_no=1,
                caller="13800000001",
                content="测试短信",
            )
            session.add(raw)
            await session.flush()
            session.add(SMSRecord(raw_record_id=raw.id, batch_id=batch.id, task_date=task_date, caller=raw.caller))
            session.add_all(
                [
                    Blacklist(item_type="phone", item_value="13800000002", source="seed"),
                    Blacklist(item_type="phone", item_value="13800000003", source="day_end_consensus"),
                ]
            )
            await session.commit()

            counts = await clear_business_data(session)

            assert counts["sms_record"] == 1
            assert await session.scalar(select(func.count()).select_from(RawSMSRecord)) == 0
            assert await session.scalar(select(func.count()).select_from(ImportFile)) == 0
            assert counts["generated_blacklist"] == 1
            assert await session.scalar(select(func.count()).select_from(Blacklist)) == 1
    finally:
        await engine.dispose()
