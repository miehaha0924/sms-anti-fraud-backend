from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ImportBatch, ImportFile, RawSMSRecord
from app.services.importer.batch_builder import DEFAULT_INTERVAL_SECONDS, build_time_batches
from app.services.importer.csv_parser import ParsedRow, ParseResult, file_sha256, parse_csv


DAY_CLOSE_CUTOFF = time(23, 55)


@dataclass(slots=True)
class ImportSummary:
    file_id: int
    task_date: date
    filename: str
    reused: bool
    total_rows: int
    valid_rows: int
    invalid_rows: int
    batch_count: int


def infer_task_date(parsed: ParseResult) -> date:
    dates = {row.receive_time.date() for row in parsed.rows if row.receive_time is not None}
    if not dates:
        raise ValueError("CSV 缺少可解析的时间字段，无法推导 task_date")
    if len(dates) > 1:
        joined = ", ".join(str(item) for item in sorted(dates))
        raise ValueError(f"CSV 包含多个自然日，无法作为单日文件导入: {joined}")
    return next(iter(dates))


def receive_time_bounds(rows: list[ParsedRow]) -> tuple[datetime | None, datetime | None]:
    values = [row.receive_time for row in rows if row.receive_time is not None]
    if not values:
        return None, None
    return min(values), max(values)


def has_close_signal(task_date: date, max_receive_time: datetime | None) -> bool:
    if max_receive_time is None:
        return False
    return max_receive_time >= datetime.combine(task_date, DAY_CLOSE_CUTOFF)


async def import_csv_file(
    session: AsyncSession,
    path: str | Path,
    task_date: date | None = None,
    *,
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
    commit: bool = True,
) -> ImportSummary:
    source = Path(path).resolve()
    digest = file_sha256(source)
    existing = await session.scalar(select(ImportFile).where(ImportFile.file_sha256 == digest))
    if existing is not None:
        total_batches = len(
            (await session.scalars(select(ImportBatch.id).where(ImportBatch.file_id == existing.id))).all()
        )
        return ImportSummary(
            file_id=existing.id,
            task_date=existing.task_date,
            filename=existing.filename,
            reused=True,
            total_rows=existing.total_rows,
            valid_rows=existing.valid_rows,
            invalid_rows=existing.invalid_rows,
            batch_count=total_batches,
        )

    parsed = parse_csv(source)
    if task_date is None:
        task_date = infer_task_date(parsed)
    valid_rows = [row for row in parsed.rows if row.caller and not row.parse_error]
    batches = build_time_batches(parsed.rows, interval_seconds)
    next_daily_batch_no = (
        await session.scalar(select(func.coalesce(func.max(ImportBatch.daily_batch_no), 0)).where(ImportBatch.task_date == task_date))
    ) or 0

    import_file = ImportFile(
        task_date=task_date,
        source_path=str(source),
        filename=source.name,
        file_sha256=digest,
        encoding=parsed.encoding,
        delimiter=parsed.delimiter,
        status="importing",
        total_rows=len(parsed.rows),
        valid_rows=len(valid_rows),
        invalid_rows=len(parsed.missing_caller_rows),
        error_summary={
            "missing_caller_rows": parsed.missing_caller_rows[:100],
            "missing_caller_count": len(parsed.missing_caller_rows),
        },
    )
    session.add(import_file)
    await session.flush()

    for batch in batches:
        min_receive_time, max_receive_time = receive_time_bounds(batch.rows)
        next_daily_batch_no += 1
        import_batch = ImportBatch(
            file_id=import_file.id,
            task_date=task_date,
            batch_no=batch.batch_no,
            daily_batch_no=next_daily_batch_no,
            window_start=batch.window_start,
            window_end=batch.window_end,
            min_receive_time=min_receive_time,
            max_receive_time=max_receive_time,
            has_close_signal=has_close_signal(task_date, max_receive_time),
            row_count=len(batch.rows),
            status="pending",
        )
        session.add(import_batch)
        await session.flush()
        session.add_all(
            RawSMSRecord(
                file_id=import_file.id,
                batch_id=import_batch.id,
                row_no=row.row_no,
                caller=row.caller or "",
                callee=row.callee,
                content=row.content,
                receive_time=row.receive_time,
                raw_payload=row.raw_payload,
                status="pending",
                parse_error=row.parse_error,
            )
            for row in batch.rows
        )

    import_file.status = "imported"
    import_file.imported_at = datetime.now()
    if commit:
        await session.commit()
    else:
        await session.flush()
    return ImportSummary(
        file_id=import_file.id,
        task_date=task_date,
        filename=source.name,
        reused=False,
        total_rows=import_file.total_rows,
        valid_rows=import_file.valid_rows,
        invalid_rows=import_file.invalid_rows,
        batch_count=len(batches),
    )
