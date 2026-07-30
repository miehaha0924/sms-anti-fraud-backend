from __future__ import annotations

import argparse
import asyncio
from datetime import date

from app.database import SessionLocal
from app.services.importer.batch_builder import DEFAULT_INTERVAL_SECONDS
from app.services.importer.csv_importer import import_csv_file


async def run(path: str, task_date: date, interval: int) -> None:
    async with SessionLocal() as session:
        summary = await import_csv_file(session, path, task_date, interval_seconds=interval)
        print(
            {
                "file_id": summary.file_id,
                "filename": summary.filename,
                "task_date": str(summary.task_date),
                "reused": summary.reused,
                "total_rows": summary.total_rows,
                "valid_rows": summary.valid_rows,
                "invalid_rows": summary.invalid_rows,
                "batch_count": summary.batch_count,
            }
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="将 CSV 按 5 分钟窗口导入 PostgreSQL（仅入库，不研判）")
    parser.add_argument("path", help="CSV 文件路径")
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="归属自然日 YYYY-MM-DD")
    parser.add_argument(
        "--interval",
        type=int,
        default=DEFAULT_INTERVAL_SECONDS,
        help="批次时间窗口（秒），默认 300（5 分钟）",
    )
    args = parser.parse_args()
    asyncio.run(run(args.path, args.date, args.interval))


if __name__ == "__main__":
    main()
